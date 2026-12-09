"""Maintenance scenarios against real migrations and independent connections."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
import time
from uuid import uuid4

import pytest
from psycopg.errors import CheckViolation
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.errors import ApiError
from app.maintenance_operations import (open_maintenance, close_maintenance,
    run_open_maintenance, run_close_maintenance)
from app.orm import Maintenance, Vehicle
from app.transactions import operation
from test_python_rental_start import rental_database, execute, call
from test_python_finish_payments import snapshot, finish


@pytest.fixture(autouse=True)
def maintenance_admin(rental_database):
    _, settings = rental_database
    execute(settings, "UPDATE users SET role='admin', verification_status=NULL WHERE id=1")


def opened(factory, key=None, **changes):
    args = dict(actor_id=1, vehicle_id=1, reason=' inspection ', request_key=key or uuid4())
    args.update(changes)
    return run_open_maintenance(factory, **args)


def closed(factory, job, key=None, **changes):
    args = dict(actor_id=1, maintenance_id=job, end_km=80, end_fuel=15,
                request_key=key or uuid4())
    args.update(changes)
    return run_close_maintenance(factory, **args)


@pytest.fixture
def closed_manual_job(rental_database):
    factory, settings = rental_database
    open_key, close_key = uuid4(), uuid4()
    result = opened(factory, open_key)
    receipt = closed(factory, result['maintenance_id'], close_key)
    execute(settings, 'UPDATE vehicles SET kilometrage=90,fuel_level=50')
    return factory, settings, open_key, close_key, result, receipt


def test_key_replay_after_close_and_later_vehicle_changes(closed_manual_job):
    factory, settings, ok, ck, result, receipt = closed_manual_job
    before = snapshot(settings)
    assert opened(factory, ok, reason='inspection') == result
    assert closed(factory, result['maintenance_id'], ck) == receipt
    with pytest.raises(ApiError) as error:
        closed(factory, result['maintenance_id'])
    assert error.value.code == 'ALREADY_CLOSED'
    assert snapshot(settings) == before


@pytest.mark.parametrize('action,changes', [
    pytest.param('open', {'reason': 'changed'}, id='open-reason'),
    pytest.param('open', {'vehicle_id': 999}, id='open-vehicle'),
    pytest.param('close', {'end_km': 90}, id='close-odometer'),
    pytest.param('close', {'maintenance_id': 999}, id='close-job'),
])
def test_changed_key_parameters_leave_all_tables_unchanged(closed_manual_job, action, changes):
    factory, settings, ok, ck, result, _ = closed_manual_job
    before = snapshot(settings)
    with pytest.raises(ApiError) as error:
        if action == 'open':
            opened(factory, ok, **changes)
        else:
            args = dict(maintenance_id=result['maintenance_id'])
            args.update(changes)
            job = args.pop('maintenance_id')
            closed(factory, job, ck, **args)
    assert (error.value.code, error.value.field) == ('KEY_REUSED', 'request_key')
    assert snapshot(settings) == before


@pytest.fixture
def open_manual_job(rental_database):
    factory, settings = rental_database
    return factory, settings, opened(factory)['maintenance_id']


@pytest.mark.parametrize('fuel,code', [
    pytest.param(14, 'FUEL_TOO_LOW', id='below-release-threshold'),
    pytest.param(-1, 'INVALID_FUEL', id='outside-fuel-range'),
])
def test_rejected_close_fuel_leaves_all_tables_unchanged(open_manual_job, fuel, code):
    factory, settings, job = open_manual_job
    before = snapshot(settings)
    with pytest.raises(ApiError) as error:
        closed(factory, job, end_fuel=fuel)
    assert (error.value.code, error.value.field) == (code, 'end_fuel')
    assert snapshot(settings) == before


@pytest.mark.parametrize('kind', ['open', 'close'])
@pytest.mark.parametrize('same_key', [True, False])
def test_waiting_connection_refreshes_state_and_key(rental_database, kind, same_key):
    factory, settings = rental_database
    job = opened(factory)['maintenance_id'] if kind == 'close' else None
    before = snapshot(settings)
    barrier, winner, release = Barrier(2), Event(), Event()
    key, pids = uuid4(), []

    def compete():
        try:
            with operation(factory, 1) as session:
                car = session.get(Vehicle, 1)
                cached = session.get(Maintenance, job) if job else None
                assert car.status == ('maintenance' if job else 'available')
                pids.append(session.scalar(text('SELECT pg_backend_pid()')))
                barrier.wait(timeout=10)
                k = key if same_key else uuid4()
                result = (close_maintenance(session, 1, job, 80, 15, k) if job else
                          open_maintenance(session, 1, 1, 'inspection', k))
                winner.set()
                assert release.wait(timeout=10)
            return result
        except ApiError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(compete) for _ in range(2)]
        try:
            assert winner.wait(timeout=10)
            deadline = time.monotonic() + 5
            while not execute(settings, "SELECT count(*) n FROM pg_stat_activity WHERE pid=ANY(%s) AND wait_event_type='Lock'", (pids,))[0]['n']:
                assert time.monotonic() < deadline
                time.sleep(.01)
        finally:
            release.set()
        results = [f.result(timeout=10) for f in futures]
    assert len(set(pids)) == 2
    successes = [r for r in results if isinstance(r, dict)]
    if same_key:
        assert len(successes) == 2 and successes[0] == successes[1]
    else:
        assert len(successes) == 1
        assert [r.code for r in results if isinstance(r, ApiError)] == [
            'ALREADY_CLOSED' if job else 'VEHICLE_UNAVAILABLE']
    after = snapshot(settings)
    assert len(after['maintenance']) == 1
    assert len(after['audit_log']) == len(before['audit_log']) + 1
    assert all(r['actor_id'] == 1 for r in after['audit_log'][len(before['audit_log']):])


def test_manual_lifecycle_sql_contract_and_audit(rental_database):
    factory, settings = rental_database
    key = uuid4()
    with operation(factory, 1) as session:
        savepoint = session.begin_nested()
        oracle = dict(session.execute(text('SELECT * FROM open_maintenance(1,1,:reason,:key)'),
                                      dict(reason=' inspection ', key=key)).mappings().one())
        savepoint.rollback()
    before = snapshot(settings)
    result = opened(factory, key)
    assert {k: v for k, v in result.items() if k not in {'maintenance_id', 'opened_at'}} == {
        k: v for k, v in oracle.items() if k not in {'maintenance_id', 'opened_at'}}
    saved = snapshot(settings)
    job = saved['maintenance'][0]
    assert (job['origin'], job['reason'], job['opened_by'], job['source_rental_id']) == (
        'manual', 'inspection', 1, None)
    assert saved['vehicles'][0]['status'] == 'maintenance'
    with pytest.raises(ApiError) as error:
        closed(factory, job['id'], end_km=59)
    assert error.value.code == 'INVALID_ODOMETER'
    assert snapshot(settings) == saved
    ck = uuid4()
    with operation(factory, 1) as session:
        savepoint = session.begin_nested()
        oracle = dict(session.execute(text('SELECT * FROM close_maintenance(1,:job,80,15::smallint,:key)'),
                                      dict(job=job['id'], key=ck)).mappings().one())
        savepoint.rollback()
    receipt = closed(factory, job['id'], ck)
    assert {k: v for k, v in receipt.items() if k != 'closed_at'} == {
        k: v for k, v in oracle.items() if k != 'closed_at'}
    after = snapshot(settings)
    car = after['vehicles'][0]
    assert (car['status'], car['kilometrage'], car['fuel_level']) == ('available', 80, 15)
    audit = after['audit_log'][len(before['audit_log']):]
    assert [(r['entity'], r['action']) for r in audit] == [
        ('vehicles', 'UPDATE'), ('vehicles', 'UPDATE')]
    assert all(r['actor_id'] == 1 for r in audit)
    assert audit[-1]['old_row']['kilometrage'] == 60
    assert audit[-1]['new_row']['kilometrage'] == 80
    # The database odometer trigger remains active for direct writes as well.
    with pytest.raises(CheckViolation, match='odometer cannot decrease'):
        execute(settings, 'UPDATE vehicles SET kilometrage=79 WHERE id=1')
    assert snapshot(settings) == after


def test_auto_low_fuel_return_can_only_be_released_with_sufficient_fuel(rental_database):
    factory, settings = rental_database
    trip = call(factory, uuid4())['rental_id']
    receipt = finish(factory, trip, end_fuel=14)
    job = receipt['maintenance_id']
    before = snapshot(settings)
    assert before['maintenance'][0]['origin'] == 'auto_low_fuel'
    assert before['maintenance'][0]['source_rental_id'] == trip
    with pytest.raises(ApiError) as error:
        opened(factory)
    assert error.value.code == 'VEHICLE_UNAVAILABLE'
    with pytest.raises(ApiError) as error:
        closed(factory, job, end_fuel=14)
    assert error.value.code == 'FUEL_TOO_LOW'
    assert snapshot(settings) == before
    closed(factory, job)
    after = snapshot(settings)
    assert after['rentals'] == before['rentals'] and after['payments'] == before['payments']
    assert len(after['maintenance']) == 1
    assert after['vehicles'][0]['status'] == 'available'
    assert call(factory, uuid4(), service_ids=[], promo_code=None)['status'] == 'active'


@pytest.mark.parametrize('action,changes,code', [
    ('open', {'actor_id': 2}, 'FORBIDDEN'),
    ('open', {'actor_id': 999}, 'NOT_FOUND'),
    ('open', {'request_key': None}, 'REQUEST_KEY_REQUIRED'),
    ('open', {'reason': '   '}, 'REASON_REQUIRED'),
    ('close', {'actor_id': 2}, 'FORBIDDEN'),
    ('close', {'request_key': None}, 'REQUEST_KEY_REQUIRED'),
])
def test_guards_leave_all_tables_unchanged(rental_database, action, changes, code):
    factory, settings = rental_database
    job = opened(factory)['maintenance_id'] if action == 'close' else None
    before = snapshot(settings)
    with pytest.raises(ApiError) as error:
        closed(factory, job, **changes) if job else opened(factory, **changes)
    assert error.value.code == code
    assert snapshot(settings) == before


def test_late_vehicle_failure_rolls_back_closed_job_key_and_audit(rental_database):
    factory, settings = rental_database
    job = opened(factory)['maintenance_id']
    execute(settings, """CREATE FUNCTION fail_maintenance_release() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'injected vehicle failure'; END $$;
        CREATE TRIGGER fail_maintenance_release BEFORE UPDATE ON vehicles
        FOR EACH ROW EXECUTE FUNCTION fail_maintenance_release();""")
    before, key = snapshot(settings), uuid4()
    with pytest.raises(DBAPIError, match='injected vehicle failure'):
        closed(factory, job, key)
    assert snapshot(settings) == before
    execute(settings, 'DROP TRIGGER fail_maintenance_release ON vehicles')
    assert closed(factory, job, key)['vehicle_status'] == 'available'
