"""Maintenance scenarios against real migrations and independent connections."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
import time
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.errors import ApiError
from app.maintenance_operations import (open_maintenance, close_maintenance,
    run_open_maintenance, run_close_maintenance)
from app.orm import Maintenance, Vehicle
from app.transactions import operation
from test_python_rental_start import rental_database, execute, call
from test_python_finish_payments import snapshot, finish


def opened(factory, key=None, **changes):
    args = dict(actor_id=1, vehicle_id=1, reason=' inspection ', request_key=key or uuid4())
    args.update(changes)
    return run_open_maintenance(factory, **args)


def closed(factory, job, key=None, **changes):
    args = dict(actor_id=1, maintenance_id=job, end_km=80, end_fuel=15,
                request_key=key or uuid4())
    args.update(changes)
    return run_close_maintenance(factory, **args)


def test_key_replay_after_close_and_later_vehicle_changes(rental_database):
    factory, settings = rental_database
    ok, ck = uuid4(), uuid4()
    result = opened(factory, ok)
    receipt = closed(factory, result['maintenance_id'], ck)
    execute(settings, 'UPDATE vehicles SET kilometrage=90,fuel_level=50')
    before = snapshot(settings)
    assert opened(factory, ok, reason='inspection') == result
    assert closed(factory, result['maintenance_id'], ck) == receipt
    for action in (lambda: opened(factory, ok, reason='changed'),
                   lambda: opened(factory, ok, vehicle_id=999),
                   lambda: closed(factory, result['maintenance_id'], ck, end_km=90),
                   lambda: closed(factory, 999, ck)):
        with pytest.raises(ApiError) as error:
            action()
        assert error.value.code == 'KEY_REUSED'
    with pytest.raises(ApiError) as error:
        closed(factory, result['maintenance_id'])
    assert error.value.code == 'ALREADY_CLOSED'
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
    assert len(after['audit_log']) == len(before['audit_log']) + 2
    assert all(r['actor_id'] == 1 for r in after['audit_log'][len(before['audit_log']):])
