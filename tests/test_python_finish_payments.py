"""Stage 3: committed scenarios, full rollback and observed Session lock races."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier, Event
import time
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, NoResultFound

from app.errors import ApiError
from app.orm import Rental, User, Vehicle
from app.payments import retry_payment, run_retry_payment
from app.rental_finish import finish_rental, run_finish_rental
from app.transactions import operation
from test_python_rental_start import call, execute, rental_database, state


def snapshot(settings):
    return {**state(settings), 'maintenance': execute(settings, 'SELECT * FROM maintenance ORDER BY id')}


def start(factory, settings, *, options=True, mode='km'):
    execute(settings, 'UPDATE tariffs SET billing_mode=%s', (mode,))
    return call(factory, uuid4(), service_ids=[1, 2] if options else [],
                promo_code='SALE' if options else None)['rental_id']


def finish(factory, trip, key=None, **changes):
    args = dict(actor_id=2, rental_id=trip, end_km=70, end_fuel=15, request_key=key or uuid4())
    args.update(changes)
    return run_finish_rental(factory, **args)


def pay(factory, trip, key=None, **changes):
    args = dict(actor_id=2, rental_id=trip, request_key=key or uuid4())
    args.update(changes)
    return run_retry_payment(factory, **args)


def rejected(code, action, field='rental_id', status=409):
    with pytest.raises(ApiError) as error:
        action()
    assert (error.value.status_code, error.value.code, error.value.field) == (status, code, field)


@pytest.mark.parametrize('fuel', [14, 15])
@pytest.mark.parametrize('mode,expected', [('km', '190.00'), ('minute', '118.00')])
def test_composite_return_snapshots_sql_parity_audit_and_replay(rental_database, fuel, mode, expected):
    factory, settings = rental_database
    trip = start(factory, settings, mode=mode)
    execute(settings, "UPDATE rentals SET start_time=clock_timestamp()-interval '61 seconds' WHERE id=%s", (trip,))
    # Late eligibility changes do not prevent returning; live prices are irrelevant.
    execute(settings, """UPDATE users SET verification_status='blocked' WHERE id=2;
        UPDATE tariffs SET unit_rate=999,enabled=false;
        UPDATE services SET price=1,enabled=false;
        UPDATE promocodes SET percent=100,enabled=false;""")
    key = uuid4()
    before = snapshot(settings)
    with operation(factory, 2) as session:
        savepoint = session.begin_nested()
        oracle = dict(session.execute(text('SELECT * FROM finish_rental(2,:trip,70,CAST(:fuel AS smallint),:key)'),
                                      dict(trip=trip, fuel=fuel, key=key)).mappings().one())
        savepoint.rollback()
    result = finish(factory, trip, key, end_fuel=fuel)
    for field in result.keys() - {'end_time', 'payment_id', 'maintenance_id'}:
        assert result[field] == oracle[field], field
    assert result['price'] == Decimal(expected)  # Discount base, then add 80 + 20.
    assert result['distance_km'] == 10 and result['debt'] == 0
    assert result['payment_status'] == 'succeeded'
    expected_status = 'maintenance' if fuel == 14 else 'available'
    assert result['vehicle_status'] == expected_status
    saved = snapshot(settings)
    row = saved['rentals'][-1]
    assert (row['status'], row['end_km'], row['end_fuel'], row['finish_key']) == ('completed', 70, fuel, key)
    payment = saved['payments'][-1]
    assert (payment['amount'], payment['status'], payment['attempted_at'], payment['request_key']) == (
        Decimal(expected), 'succeeded', result['end_time'], key)
    assert (saved['vehicles'][0]['kilometrage'], saved['vehicles'][0]['fuel_level'],
            saved['vehicles'][0]['status']) == (70, fuel, expected_status)
    assert len(saved['maintenance']) == (1 if fuel == 14 else 0)
    if fuel == 14:
        maintenance = saved['maintenance'][0]
        assert (maintenance['source_rental_id'], maintenance['origin'], maintenance['reason'],
                maintenance['opened_at']) == (trip, 'auto_low_fuel', 'low_fuel', result['end_time'])
    audits = saved['audit_log'][len(before['audit_log']):]
    assert {(a['entity'], a['action'], a['actor_id']) for a in audits} == {
        ('rentals', 'UPDATE', 2), ('vehicles', 'UPDATE', 2)}
    assert len(audits) == 2
    assert finish(factory, trip, key, end_fuel=fuel) == result
    rejected('KEY_REUSED', lambda: finish(factory, trip, key, end_km=71), 'request_key')
    rejected('ALREADY_CLOSED', lambda: finish(factory, trip))
    assert snapshot(settings) == saved


def test_failed_debt_repayment_and_original_receipts_after_refuel_and_next_trip(rental_database):
    factory, settings = rental_database
    trip = start(factory, settings)
    execute(settings, 'UPDATE payment_simulator_config SET decline=true')
    finish_key, failed_key, paid_key = uuid4(), uuid4(), uuid4()
    original = finish(factory, trip, finish_key, end_fuel=14)
    assert original['payment_status'] == 'failed' and original['debt'] == Decimal(190)
    first = pay(factory, trip, finish_key)
    assert first['payment_id'] == original['payment_id'] and first['debt'] == 190
    failed = pay(factory, trip, failed_key)
    assert failed['status'] == 'failed' and failed['amount'] == failed['debt'] == 190
    rejected('OUTSTANDING_DEBT', lambda: call(factory, uuid4(), service_ids=[], promo_code=None), 'actor_id')
    execute(settings, 'UPDATE payment_simulator_config SET decline=false')
    # Compare retry with SQL on the same initial state, then roll back its writes.
    with operation(factory, 2) as session:
        savepoint = session.begin_nested()
        oracle = dict(session.execute(text('SELECT * FROM retry_payment(2,:trip,:key)'),
                                      dict(trip=trip, key=paid_key)).mappings().one())
        savepoint.rollback()
    paid = pay(factory, trip, paid_key)
    assert {k: v for k, v in paid.items() if k not in ('payment_id', 'attempted_at')} == {
        k: v for k, v in oracle.items() if k not in ('payment_id', 'attempted_at')}
    assert paid['status'] == 'succeeded' and paid['amount'] == 190 and paid['debt'] == 0
    rejected('ALREADY_PAID', lambda: pay(factory, trip))
    # Refuel and close maintenance with the existing SQL contract (stage 4 later).
    execute(settings, """INSERT INTO users(full_name,phone,email,birth_date,password_hash,role,verification_status)
        VALUES('Operator','+73333333333','operator@test.local','1990-01-01','disabled','admin',NULL)""")
    execute(settings, 'SELECT * FROM close_maintenance(3,%s,70,80::smallint,%s)',
            (original['maintenance_id'], uuid4()))
    next_trip = start(factory, settings, options=False)
    active_state = snapshot(settings)
    assert finish(factory, trip, finish_key, end_fuel=14) == original
    assert snapshot(settings) == active_state
    finish(factory, next_trip, end_km=80, end_fuel=100)
    saved = snapshot(settings)
    execute(settings, 'UPDATE payment_simulator_config SET decline=true')
    assert finish(factory, trip, finish_key, end_fuel=14) == original
    assert pay(factory, trip, failed_key) == failed
    assert pay(factory, trip, paid_key) == paid
    assert pay(factory, trip, finish_key) == first
    rejected('KEY_REUSED', lambda: finish(factory, next_trip, finish_key, end_km=80), 'request_key')
    assert snapshot(settings) == saved
    payments = [p for p in saved['payments'] if p['rental_id'] == trip]
    assert [p['status'] for p in payments] == ['failed', 'failed', 'succeeded']
    assert sum(p['amount'] for p in payments if p['status'] == 'succeeded') == 190


def test_zero_price_succeeds_under_decline_and_same_key_survives_switch(rental_database):
    factory, settings = rental_database
    trip = start(factory, settings, options=False)
    execute(settings, 'UPDATE payment_simulator_config SET decline=true')
    key = uuid4()
    receipt = finish(factory, trip, key, end_km=60, end_fuel=0)
    assert receipt['price'] == receipt['debt'] == 0
    assert receipt['payment_status'] == 'succeeded' and receipt['maintenance_id'] is not None
    assert pay(factory, trip, key)['amount'] == 0
    rejected('ALREADY_PAID', lambda: pay(factory, trip))
    saved = snapshot(settings)
    execute(settings, 'UPDATE payment_simulator_config SET decline=false')
    assert finish(factory, trip, key, end_km=60, end_fuel=0) == receipt
    assert snapshot(settings) == saved


@pytest.mark.parametrize('action,changes,code,field,status', [
    pytest.param(finish, {'actor_id': 1}, 'NOT_FOUND', 'rental_id', 404, id='finish-foreign-owner'),
    pytest.param(pay, {'actor_id': 1}, 'NOT_FOUND', 'rental_id', 404, id='payment-foreign-owner'),
    pytest.param(finish, {'actor_id': 999}, 'NOT_FOUND', 'actor_id', 404, id='finish-missing-actor'),
    pytest.param(pay, {'actor_id': 999}, 'NOT_FOUND', 'actor_id', 404, id='payment-missing-actor'),
    pytest.param(finish, {'request_key': None}, 'REQUEST_KEY_REQUIRED', 'request_key', 422, id='finish-missing-key'),
    pytest.param(pay, {'request_key': None}, 'REQUEST_KEY_REQUIRED', 'request_key', 422, id='payment-missing-key'),
    pytest.param(finish, {'end_km': 59}, 'INVALID_ODOMETER', 'end_km', 422, id='odometer-below-start'),
    pytest.param(finish, {'end_km': None}, 'INVALID_ODOMETER', 'end_km', 422, id='odometer-missing'),
    pytest.param(finish, {'end_fuel': -1}, 'INVALID_FUEL', 'end_fuel', 422, id='fuel-below-zero'),
    pytest.param(finish, {'end_fuel': 101}, 'INVALID_FUEL', 'end_fuel', 422, id='fuel-above-hundred'),
    pytest.param(finish, {'end_fuel': None}, 'INVALID_FUEL', 'end_fuel', 422, id='fuel-missing'),
    pytest.param(pay, {}, 'RENTAL_NOT_COMPLETED', 'rental_id', 409, id='payment-active-rental'),
])
def test_return_and_payment_guards_leave_complete_state_unchanged(
        rental_database, action, changes, code, field, status):
    factory, settings = rental_database
    trip = start(factory, settings)
    before = snapshot(settings)
    rejected(code, lambda: action(factory, trip, **changes), field, status)
    assert snapshot(settings) == before


@pytest.mark.parametrize('action', [finish, pay], ids=['finish', 'payment'])
def test_admin_cannot_return_or_pay_client_rental(rental_database, action):
    factory, settings = rental_database
    trip = start(factory, settings)
    execute(settings, "UPDATE users SET role='admin',verification_status=NULL WHERE id=2")
    before = snapshot(settings)
    rejected('FORBIDDEN', lambda: action(factory, trip), 'actor_id', 403)
    assert snapshot(settings) == before


def test_return_cannot_decrease_current_vehicle_odometer(rental_database):
    factory, settings = rental_database
    trip = start(factory, settings)
    execute(settings, 'UPDATE vehicles SET kilometrage=65')
    before = snapshot(settings)
    rejected('INVALID_ODOMETER', lambda: finish(factory, trip, end_km=64), 'end_km', 422)
    assert snapshot(settings) == before


def test_return_requires_rented_vehicle(rental_database):
    factory, settings = rental_database
    trip = start(factory, settings)
    execute(settings, "UPDATE vehicles SET status='maintenance'")
    before = snapshot(settings)
    rejected('VEHICLE_UNAVAILABLE', lambda: finish(factory, trip), 'vehicle_id')
    assert snapshot(settings) == before


@pytest.mark.parametrize('action', [finish, pay], ids=['finish', 'payment'])
def test_missing_simulator_config_rolls_back_and_saved_attempt_replays_without_it(rental_database, action):
    factory, settings = rental_database
    trip = start(factory, settings)
    if action is pay:
        execute(settings, 'UPDATE payment_simulator_config SET decline=true')
        finish(factory, trip)
    execute(settings, 'DELETE FROM payment_simulator_config')
    before, key = snapshot(settings), uuid4()
    with pytest.raises(NoResultFound):
        action(factory, trip, key)
    assert snapshot(settings) == before
    execute(settings, 'INSERT INTO payment_simulator_config(singleton) VALUES(true)')
    result = action(factory, trip, key)
    saved = snapshot(settings)
    execute(settings, 'DELETE FROM payment_simulator_config')
    assert action(factory, trip, key) == result
    assert snapshot(settings) == saved


@pytest.mark.parametrize('action', [finish, pay], ids=['finish', 'payment'])
def test_unexpected_unique_violation_propagates_without_transaction_retry(rental_database, action):
    factory, settings = rental_database
    trip = start(factory, settings)
    if action is pay:
        execute(settings, 'UPDATE payment_simulator_config SET decline=true')
        finish(factory, trip)
        execute(settings, 'UPDATE payment_simulator_config SET decline=false')
    # A real unrelated 23505 at payment insertion. Sequence increments survive
    # rollback and reveal whether the wrapper attempted an unwanted retry.
    execute(settings, """CREATE SEQUENCE unexpected_unique_probe;
        CREATE FUNCTION duplicate_payment_service() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM nextval('unexpected_unique_probe');
            INSERT INTO services(name,price) VALUES('Seat',1);
            RETURN NEW;
        END $$;
        CREATE TRIGGER duplicate_payment_service BEFORE INSERT ON payments
        FOR EACH ROW EXECUTE FUNCTION duplicate_payment_service();""")
    before, key = snapshot(settings), uuid4()
    with pytest.raises(DBAPIError) as error:
        action(factory, trip, key)
    assert error.value.orig.sqlstate == '23505'
    assert error.value.orig.diag.constraint_name == 'services_name_key'
    assert execute(settings, 'SELECT last_value FROM unexpected_unique_probe')[0]['last_value'] == 1
    assert snapshot(settings) == before
    execute(settings, 'DROP TRIGGER duplicate_payment_service ON payments')
    assert action(factory, trip, key)['status'] == ('completed' if action is finish else 'succeeded')


def test_late_maintenance_failure_rolls_back_return_payment_car_audit_and_key(rental_database):
    factory, settings = rental_database
    trip = start(factory, settings)
    execute(settings, """CREATE FUNCTION fail_return() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'late maintenance failure'; END $$;
        CREATE TRIGGER fail_return BEFORE INSERT ON maintenance
        FOR EACH ROW EXECUTE FUNCTION fail_return();""")
    key = uuid4()
    before = snapshot(settings)
    with pytest.raises(DBAPIError, match='late maintenance failure'):
        finish(factory, trip, key, end_fuel=14)
    assert snapshot(settings) == before
    execute(settings, 'DROP TRIGGER fail_return ON maintenance')
    assert finish(factory, trip, key, end_fuel=14)['status'] == 'completed'


def test_payment_commit_failure_rolls_back_attempt_and_key(rental_database):
    factory, settings = rental_database
    trip = start(factory, settings)
    execute(settings, 'UPDATE payment_simulator_config SET decline=true')
    finish(factory, trip)
    execute(settings, """UPDATE payment_simulator_config SET decline=false;
        CREATE FUNCTION fail_payment() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'deferred payment failure'; END $$;
        CREATE CONSTRAINT TRIGGER fail_payment AFTER INSERT ON payments
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_payment();""")
    before, key = snapshot(settings), uuid4()
    with pytest.raises(DBAPIError, match='deferred payment failure'):
        pay(factory, trip, key)
    assert snapshot(settings) == before
    execute(settings, 'DROP TRIGGER fail_payment ON payments')
    assert pay(factory, trip, key)['status'] == 'succeeded'


@pytest.mark.parametrize('kind', ['finish', 'payment'])
@pytest.mark.parametrize('same_key', [True, False])
def test_two_sessions_observe_lock_refresh_and_never_double_charge(rental_database, kind, same_key):
    factory, settings = rental_database
    trip = start(factory, settings)
    if kind == 'payment':
        execute(settings, 'UPDATE payment_simulator_config SET decline=true')
        finish(factory, trip)
        execute(settings, 'UPDATE payment_simulator_config SET decline=false')
    barrier, winner, release = Barrier(2), Event(), Event()
    key, pids = uuid4(), []
    before = snapshot(settings)

    def compete():
        try:
            with operation(factory, 2) as session:
                # Force stale identity-map state before the other transaction commits.
                session.get(User, 2)
                cached = session.get(Rental, trip)
                car = session.get(Vehicle, 1)
                assert cached.status == ('active' if kind == 'finish' else 'completed')
                assert car.status == ('rented' if kind == 'finish' else 'available')
                pids.append(session.scalar(text('SELECT pg_backend_pid()')))
                barrier.wait(timeout=10)
                request_key = key if same_key else uuid4()
                if kind == 'finish':
                    result = finish_rental(session, 2, trip, 70, 14, request_key)
                else:
                    result = retry_payment(session, 2, trip, request_key)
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
            while not execute(settings, "SELECT count(*) AS n FROM pg_stat_activity WHERE pid=ANY(%s) AND wait_event_type='Lock'", (pids,))[0]['n']:
                assert time.monotonic() < deadline, 'second Session never waited on a real lock'
                time.sleep(0.01)
        finally:
            release.set()
        results = [f.result(timeout=10) for f in futures]
    assert len(set(pids)) == 2
    successes = [r for r in results if isinstance(r, dict)]
    if same_key:
        assert len(successes) == 2 and successes[0] == successes[1]
    else:
        errors = [r for r in results if isinstance(r, ApiError)]
        assert len(successes) == len(errors) == 1
        assert errors[0].code == ('ALREADY_CLOSED' if kind == 'finish' else 'ALREADY_PAID')
    after = snapshot(settings)
    assert len(after['payments']) == len(before['payments']) + 1
    assert sum(p['status'] == 'succeeded' for p in after['payments'] if p['rental_id'] == trip) == 1
    assert len(after['maintenance']) == (1 if kind == 'finish' else 0)
    assert len(after['audit_log']) == len(before['audit_log']) + (2 if kind == 'finish' else 0)


@pytest.mark.parametrize('kind', ['finish', 'payment'])
@pytest.mark.parametrize('sqlstate', ['40001', '40P01', '23505'])
def test_transaction_conflicts_retry_whole_operation_then_report_exhaustion(rental_database, kind, sqlstate):
    factory, settings = rental_database
    trip = start(factory, settings)
    if kind == 'payment':
        execute(settings, 'UPDATE payment_simulator_config SET decline=true')
        finish(factory, trip)
        execute(settings, 'UPDATE payment_simulator_config SET decline=false')
    # The sequence survives rollback: fail once, succeed, then fail all 3 retries.
    # payments is reached after updating rentals in finish, so the first failed
    # transaction must also roll back its rental audit and finish key.
    execute(settings, f"""CREATE SEQUENCE conflict_probe;
        CREATE FUNCTION payment_conflict() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE n bigint := nextval('conflict_probe');
        BEGIN
            IF n <> 2 THEN
                RAISE EXCEPTION USING ERRCODE='{sqlstate}', MESSAGE='injected payment conflict',
                    CONSTRAINT='payments_rental_id_request_key_key';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER payment_conflict BEFORE INSERT ON payments
        FOR EACH ROW EXECUTE FUNCTION payment_conflict();""")
    action = finish if kind == 'finish' else pay
    key, before = uuid4(), snapshot(settings)
    result = action(factory, trip, key)
    assert execute(settings, 'SELECT last_value FROM conflict_probe')[0]['last_value'] == 2
    saved = snapshot(settings)
    assert len(saved['payments']) == len(before['payments']) + 1
    assert len(saved['audit_log']) == len(before['audit_log']) + (2 if kind == 'finish' else 0)
    assert action(factory, trip, key) == result
    assert snapshot(settings) == saved
    # A new unpaid trip lets the same probe exercise exhaustion independently.
    next_trip = start(factory, settings, options=False)
    if kind == 'payment':
        execute(settings, 'DROP TRIGGER payment_conflict ON payments; UPDATE payment_simulator_config SET decline=true')
        finish(factory, next_trip, end_km=80)
        execute(settings, """UPDATE payment_simulator_config SET decline=false;
            CREATE TRIGGER payment_conflict BEFORE INSERT ON payments
            FOR EACH ROW EXECUTE FUNCTION payment_conflict();""")
    next_key, before = uuid4(), snapshot(settings)
    next_action = (lambda: finish(factory, next_trip, next_key, end_km=80)) if kind == 'finish' else (lambda: pay(factory, next_trip, next_key))
    rejected('KEY_REUSED' if sqlstate == '23505' else 'TEMPORARILY_UNAVAILABLE', next_action,
             'request_key' if sqlstate == '23505' else None, 409 if sqlstate == '23505' else 503)
    assert execute(settings, 'SELECT last_value FROM conflict_probe')[0]['last_value'] == 5
    assert snapshot(settings) == before
    execute(settings, 'DROP TRIGGER payment_conflict ON payments')
    assert next_action()['status'] == ('completed' if kind == 'finish' else 'succeeded')
