"""Scenario tests against real migrations; SQL remains the compatibility oracle."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier, Event
import time
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.errors import ApiError
from app.orm import User, Vehicle
from app.rental_start import run_start_rental, start_rental
from app.transactions import operation
from test_start_rental import SETUP


@pytest.fixture
def rental_database(orm_database):
    factory, settings = orm_database
    with psycopg.connect(**settings.connection_kwargs()) as conn:
        conn.execute(SETUP)
    return factory, settings


def execute(settings, statement, params=None):
    with psycopg.connect(**settings.connection_kwargs(), row_factory=dict_row) as conn:
        conn.execute(sql.SQL('SET LOCAL search_path={}').format(sql.Identifier(settings.schema)))
        cur = conn.execute(statement, params)
        return cur.fetchall() if cur.description else None


def state(settings):
    # Compare complete rows, including audit data, rather than only counts.
    return {table: execute(settings, f'SELECT * FROM {table} ORDER BY 1,2')
            for table in ('rentals', 'rental_services', 'user_promocodes', 'vehicles', 'payments', 'audit_log')}


def call(factory, key, **changes):
    args = dict(actor_id=2, vehicle_id=1, tariff_id=1, service_ids=[2, 1], promo_code=' sale ', request_key=key)
    args.update(changes)
    return run_start_rental(factory, **args)


def sql_start(session, args):
    return session.execute(text('''SELECT * FROM start_rental(:actor_id,:vehicle_id,:tariff_id,
        CAST(:service_ids AS bigint[]),:promo_code,:request_key)'''), args).mappings().one()


def test_success_matches_sql_snapshots_audit_and_replay(rental_database):
    factory, settings = rental_database
    key = uuid4()
    args = dict(actor_id=2, vehicle_id=1, tariff_id=1, service_ids=[2, 1], promo_code=' sale ', request_key=key)
    # Exactly the same initial rows, SQL's writes rolled back before Python.
    with operation(factory, 2) as session:
        savepoint = session.begin_nested()
        oracle = dict(sql_start(session, args))
        savepoint.rollback()
    result = call(factory, key)
    for field in result.keys() - {'rental_id', 'start_time'}:
        assert result[field] == oracle[field], field
    assert result['start_km'] == 60 and result['start_fuel'] == 50
    assert result['service_snapshots'] == [dict(service_id=1, unit_price=Decimal(80)),
                                           dict(service_id=2, unit_price=Decimal(20))]
    assert result['discount_pct'] == Decimal(10)
    saved = state(settings)
    trip = saved['rentals'][-1]
    assert trip['start_payload'] == dict(vehicle_id=1, tariff_id=1, service_ids=[1, 2], promo_code='SALE')
    assert saved['vehicles'][0]['status'] == 'rented'
    assert len(saved['payments']) == 3
    assignment = saved['user_promocodes'][0]
    assert assignment['rental_id'] == result['rental_id']
    assert assignment['used_at'] == result['start_time']
    audit = [r for r in saved['audit_log'] if r['actor_id'] == 2]
    assert {(r['entity'], r['action']) for r in audit} == {('rentals', 'INSERT'), ('vehicles', 'UPDATE')}
    assert call(factory, key, service_ids=[1, 2], promo_code='SALE') == result
    assert state(settings) == saved
    # Finish through the unchanged SQL path, then change every live input.
    execute(settings, 'SELECT * FROM finish_rental(2,%s,60,50::smallint,%s)', (result['rental_id'], uuid4()))
    execute(settings, """UPDATE tariffs SET unit_rate=99,billing_mode='km',enabled=false;
        UPDATE services SET price=999,enabled=false;
        UPDATE promocodes SET percent=50,enabled=false;
        UPDATE users SET verification_status='blocked' WHERE id=2;
        UPDATE vehicles SET kilometrage=100,fuel_level=80;""")
    before_replay = state(settings)
    assert call(factory, key) == result
    assert state(settings) == before_replay
    for changes in (dict(vehicle_id=999), dict(tariff_id=None), dict(service_ids=[]), dict(promo_code=None)):
        with pytest.raises(ApiError) as error:
            call(factory, key, **changes)
        assert (error.value.code, error.value.field) == ('KEY_REUSED', 'request_key')
    assert state(settings) == before_replay


@pytest.mark.parametrize('setup,changes,code,field', [
    pytest.param('', dict(actor_id=999), 'NOT_FOUND', 'actor_id', id='missing-client'),
    pytest.param("UPDATE users SET role='admin',verification_status=NULL WHERE id=2", {}, 'FORBIDDEN', 'actor_id', id='wrong-role'),
    pytest.param('', dict(request_key=None), 'REQUEST_KEY_REQUIRED', 'request_key', id='missing-key'),
    pytest.param('', dict(service_ids=[1, 1]), 'DUPLICATE_SERVICES', 'service_ids', id='duplicate-services'),
    pytest.param('', dict(service_ids=[[1, 2]]), 'INVALID_SERVICES', 'service_ids', id='nested-services'),
    pytest.param('', dict(service_ids=[None]), 'INVALID_SERVICES', 'service_ids', id='null-service'),
    pytest.param('', dict(tariff_id=None), 'TARIFF_REQUIRED', 'tariff_id', id='missing-tariff'),
    pytest.param("UPDATE users SET verification_status='blocked' WHERE id=2", {}, 'DRIVER_NOT_ELIGIBLE', 'verification_status', id='blocked-client'),
    pytest.param("UPDATE users SET birth_date=(clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date-interval '18 years'+interval '1 day' WHERE id=2", {}, 'DRIVER_NOT_ELIGIBLE', 'driving_license', id='underage'),
    pytest.param('DELETE FROM driving_licenses CASCADE', {}, 'DRIVER_NOT_ELIGIBLE', 'driving_license', id='missing-license'),
    pytest.param("UPDATE license_categories SET category='A'", {}, 'DRIVER_NOT_ELIGIBLE', 'driving_license', id='wrong-category'),
    pytest.param("UPDATE driving_licenses SET issue_date=issue_date+2,expiration_date=expiration_date+2", {}, 'DRIVER_NOT_ELIGIBLE', 'driving_license', id='future-license'),
    pytest.param("UPDATE driving_licenses SET issue_date=issue_date-10,expiration_date=issue_date", {}, 'DRIVER_NOT_ELIGIBLE', 'driving_license', id='expired-license'),
    pytest.param('', dict(vehicle_id=999), 'NOT_FOUND', 'vehicle_id', id='missing-vehicle'),
    pytest.param("UPDATE vehicles SET status='maintenance',fuel_level=14", {}, 'VEHICLE_UNAVAILABLE', 'vehicle_id', id='low-fuel'),
    pytest.param("INSERT INTO maintenance(vehicle_id,origin,reason,opened_at) VALUES(1,'auto_low_fuel','low_fuel',now())", {}, 'VEHICLE_UNAVAILABLE', 'vehicle_id', id='open-maintenance'),
    pytest.param('', dict(tariff_id=999), 'TARIFF_NOT_FOUND', 'tariff_id', id='unknown-tariff'),
    pytest.param('UPDATE tariffs SET enabled=false', {}, 'TARIFF_UNAVAILABLE', 'tariff_id', id='disabled-tariff'),
    pytest.param('UPDATE services SET enabled=false WHERE id=1', {}, 'INVALID_SERVICES', 'service_ids', id='disabled-service'),
    pytest.param('', dict(service_ids=[999]), 'INVALID_SERVICES', 'service_ids', id='unknown-service'),
    pytest.param('', dict(promo_code='unknown'), 'INVALID_PROMOCODE', 'promo_code', id='unknown-promo'),
    pytest.param('DELETE FROM user_promocodes', {}, 'INVALID_PROMOCODE', 'promo_code', id='unassigned-promo'),
    pytest.param('UPDATE promocodes SET enabled=false', {}, 'INVALID_PROMOCODE', 'promo_code', id='disabled-promo'),
    pytest.param("UPDATE promocodes SET valid_from=clock_timestamp()+interval '1 hour'", {}, 'INVALID_PROMOCODE', 'promo_code', id='future-promo'),
    pytest.param("UPDATE promocodes SET valid_until=clock_timestamp()-interval '1 second'", {}, 'INVALID_PROMOCODE', 'promo_code', id='expired-promo'),
    pytest.param("UPDATE user_promocodes SET assigned_at=clock_timestamp()+interval '1 hour'", {}, 'INVALID_PROMOCODE', 'promo_code', id='future-assignment'),
    pytest.param("UPDATE payments SET status='failed'", dict(actor_id=1), 'DRIVER_NOT_ELIGIBLE', 'verification_status', id='eligibility-before-debt'),
    pytest.param("UPDATE users SET verification_status='verified' WHERE id=1; UPDATE payments SET status='failed'", dict(actor_id=1), 'OUTSTANDING_DEBT', 'actor_id', id='outstanding-debt'),
])
def test_business_rejections_match_sql_and_leave_no_partial_rows(
        rental_database, setup, changes, code, field):
    factory, settings = rental_database
    baseline = state(settings)
    args = dict(actor_id=2, vehicle_id=1, tariff_id=1, service_ids=[2, 1], promo_code='SALE', request_key=uuid4())
    args.update(changes)
    with operation(factory, 2) as session:
        outer = session.begin_nested()
        if setup:
            session.execute(text(setup))
        sql_savepoint = session.begin_nested()
        with pytest.raises(DBAPIError) as sql_error:
            sql_start(session, args)
        sql_savepoint.rollback()
        assert sql_error.value.orig.diag.message_primary == code, changes
        assert sql_error.value.orig.diag.message_detail == '{"field":"' + field + '"}'
        before = {table: session.execute(text(f'SELECT * FROM {table} ORDER BY 1,2')).mappings().all()
                  for table in baseline}
        with pytest.raises(ApiError) as py_error:
            start_rental(session, **args)
        assert (py_error.value.code, py_error.value.field) == (code, field), (setup, changes)
        after = {table: session.execute(text(f'SELECT * FROM {table} ORDER BY 1,2')).mappings().all()
                 for table in baseline}
        assert after == before, (setup, changes)
        outer.rollback()
    assert state(settings) == baseline, (setup, changes)


def test_active_rental_and_consumed_promocode(rental_database):
    factory, settings = rental_database
    first = call(factory, uuid4())
    saved = state(settings)
    with pytest.raises(ApiError) as error:
        call(factory, uuid4())
    assert error.value.code == 'ACTIVE_RENTAL'
    assert state(settings) == saved
    execute(settings, 'SELECT * FROM finish_rental(2,%s,60,50::smallint,%s)', (first['rental_id'], uuid4()))
    saved = state(settings)
    with pytest.raises(ApiError) as error:
        call(factory, uuid4())
    assert error.value.code == 'INVALID_PROMOCODE'
    assert state(settings) == saved
    # NULL services and a space-only promo normalize to [] and NULL.
    second = call(factory, uuid4(), service_ids=None, promo_code='   ')
    assert second['discount_pct'] == 0 and second['service_snapshots'] == []


def test_late_sql_failure_rolls_back_everything_and_key_can_retry(rental_database):
    factory, settings = rental_database
    execute(settings, """CREATE FUNCTION fail_car() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'injected late failure'; END $$;
        CREATE TRIGGER fail_car BEFORE UPDATE ON vehicles FOR EACH ROW EXECUTE FUNCTION fail_car();""")
    before = state(settings)
    key = uuid4()
    with pytest.raises(DBAPIError):
        call(factory, key)
    assert state(settings) == before
    execute(settings, 'DROP TRIGGER fail_car ON vehicles')
    assert call(factory, key)['status'] == 'active'


@pytest.mark.parametrize('same_client', [False, True])
def test_two_sessions_compete_for_one_vehicle_and_refresh_cached_rows(rental_database, same_client):
    factory, settings = rental_database
    execute(settings, """UPDATE users SET verification_status='verified' WHERE id=1;
        INSERT INTO driving_licenses(user_id,driving_license_id,issue_date,expiration_date)
        VALUES(1,'RACE-LICENSE',current_date-1,current_date+1);
        INSERT INTO license_categories SELECT id,'B' FROM driving_licenses WHERE user_id=1;
        INSERT INTO user_promocodes(user_id,promocode_id,assigned_at) VALUES(1,1,now()-interval '1 hour');""")
    barrier, started, release = Barrier(2), Event(), Event()
    pids = []
    shared_key = uuid4()

    def compete(actor):
        try:
            with operation(factory, actor) as session:
                # Force identity-map reuse, including on the losing Session.
                cached = session.get(Vehicle, 1)
                user = session.get(User, actor)
                assert cached.status == 'available' and user.role == 'client'
                pids.append(session.scalar(text('SELECT pg_backend_pid()')))
                barrier.wait(timeout=10)
                result = start_rental(session, actor, 1, 1, [1, 2], 'SALE', shared_key if same_client else uuid4())
                started.set()
                assert release.wait(timeout=10)
            return result
        except ApiError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(compete, actor) for actor in ((2, 2) if same_client else (1, 2))]
        try:
            assert started.wait(timeout=10)
            deadline = time.monotonic() + 5
            while True:
                waiting = execute(settings, "SELECT count(*) AS n FROM pg_stat_activity WHERE pid=ANY(%s) AND wait_event_type='Lock'", (pids,))[0]['n']
                if waiting:
                    break
                assert time.monotonic() < deadline, 'second Session never waited on a database lock'
                time.sleep(0.01)
        finally:
            release.set()
        results = [f.result(timeout=10) for f in futures]
    winners = [r for r in results if isinstance(r, dict)]
    losers = [r for r in results if isinstance(r, ApiError)]
    if same_client:
        assert len(winners) == 2 and not losers
        assert winners[0] == winners[1]
    else:
        assert len(winners) == len(losers) == 1
        assert losers[0].code == 'VEHICLE_UNAVAILABLE'
    assert len(set(pids)) == 2
    saved = state(settings)
    active = [r for r in saved['rentals'] if r['status'] == 'active']
    assert len(active) == 1 and active[0]['id'] == winners[0]['rental_id']
    assert saved['vehicles'][0]['status'] == 'rented'
    assert len(saved['rental_services']) == 2
    assert sum(r['used_at'] is not None for r in saved['user_promocodes']) == 1
    assert len(saved['payments']) == 3
    audits = [r for r in saved['audit_log'] if r['entity'] == 'rentals'
              and r['entity_id'] == active[0]['id'] and r['action'] == 'INSERT']
    assert len(audits) == 1 and audits[0]['actor_id'] == active[0]['user_id']


@pytest.mark.parametrize('license_dates', ['today,today+1', 'today-1,today'],
                         ids=['issued-today', 'expires-today'])
def test_moscow_date_boundaries_and_empty_options(rental_database, license_dates):
    factory, settings = rental_database
    with operation(factory, 2) as session:
        savepoint = session.begin_nested()
        session.execute(text("SET LOCAL TIME ZONE 'Pacific/Honolulu'"))
        session.execute(text("""UPDATE users SET birth_date=(clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date-interval '18 years' WHERE id=2;
            UPDATE vehicles SET fuel_level=15;"""))
        # Static expressions above cover both inclusive license endpoints.
        session.execute(text(f"""WITH d AS (SELECT (clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date AS today)
            UPDATE driving_licenses SET (issue_date,expiration_date)=(SELECT {license_dates} FROM d)"""))
        result = start_rental(session, 2, 1, 1, None, ' ', uuid4())
        assert result['start_fuel'] == 15 and result['discount_pct'] == 0
        assert result['service_snapshots'] == []
        savepoint.rollback()


def test_unicode_promocode_normalization_and_replay(rental_database):
    factory, settings = rental_database
    # Python str.upper() and the database collation disagree on some Unicode.
    # The request payload must retain SQL's normalization for existing keys.
    execute(settings, "UPDATE promocodes SET code=upper('straße')")
    key = uuid4()
    result = call(factory, key, promo_code=' straße ')
    normalized = execute(settings, "SELECT upper('straße') AS code")[0]['code']
    assert result['discount_pct'] == 10
    assert call(factory, key, promo_code=normalized) == result


RETRY_CONFLICTS = [
    pytest.param('23505', 'rentals_user_id_start_key_key', id='start-key'),
    pytest.param('23505', 'one_active_client', id='active-client'),
    pytest.param('23505', 'one_active_vehicle', id='active-vehicle'),
    pytest.param('40001', '', id='serialization-failure'),
    pytest.param('40P01', '', id='deadlock'),
]


def install_conflict_probe(settings, sqlstate, constraint, failures):
    # A real database error at the final write; sequence increments survive rollback.
    # All interpolated values are constants supplied by the test parametrization.
    execute(settings, f"""CREATE SEQUENCE retry_probe;
        CREATE FUNCTION retry_car() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF nextval('retry_probe') <= {failures} THEN
                RAISE EXCEPTION USING ERRCODE='{sqlstate}', MESSAGE='injected conflict', CONSTRAINT='{constraint}';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER retry_car BEFORE UPDATE ON vehicles FOR EACH ROW EXECUTE FUNCTION retry_car();""")


@pytest.mark.parametrize('sqlstate,constraint', RETRY_CONFLICTS)
def test_retryable_database_conflicts_roll_back_whole_attempt(rental_database, sqlstate, constraint):
    factory, settings = rental_database
    install_conflict_probe(settings, sqlstate, constraint, failures=1)
    before = state(settings)
    key = uuid4()
    result = call(factory, key)
    after = state(settings)
    assert len(after['rentals']) == len(before['rentals']) + 1
    assert len(after['rental_services']) == len(before['rental_services']) + 2
    assert len(after['audit_log']) == len(before['audit_log']) + 2
    assignment = after['user_promocodes'][0]
    assert assignment['rental_id'] == result['rental_id']
    assert assignment['used_at'] == result['start_time']
    assert execute(settings, 'SELECT last_value FROM retry_probe')[0]['last_value'] == 2
    assert call(factory, key) == result
    assert state(settings) == after


@pytest.mark.parametrize('sqlstate,constraint', RETRY_CONFLICTS)
def test_retry_exhaustion_rolls_back_all_attempts(rental_database, sqlstate, constraint):
    factory, settings = rental_database
    install_conflict_probe(settings, sqlstate, constraint, failures=3)
    before = state(settings)
    key = uuid4()
    with pytest.raises(ApiError) as error:
        call(factory, key)
    expected = {
        'rentals_user_id_start_key_key': (409, 'KEY_REUSED', 'request_key'),
        'one_active_client': (409, 'ACTIVE_RENTAL', 'actor_id'),
        'one_active_vehicle': (409, 'VEHICLE_UNAVAILABLE', 'vehicle_id'),
    }.get(constraint, (503, 'TEMPORARILY_UNAVAILABLE', None))
    assert (error.value.status_code, error.value.code, error.value.field) == expected
    assert execute(settings, 'SELECT last_value FROM retry_probe')[0]['last_value'] == 3
    assert state(settings) == before
    execute(settings, 'DROP TRIGGER retry_car ON vehicles')
    result = call(factory, key)
    assert result['status'] == 'active' and call(factory, key) == result


def test_unrelated_unique_constraint_propagates_without_retry(rental_database):
    factory, settings = rental_database
    # Cause a genuine services_name_key violation, rather than a configured mock.
    execute(settings, """CREATE SEQUENCE retry_probe;
        CREATE FUNCTION duplicate_service() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM nextval('retry_probe');
            INSERT INTO services(name,price) VALUES('Seat',1);
            RETURN NEW;
        END $$;
        CREATE TRIGGER duplicate_service BEFORE UPDATE ON vehicles
        FOR EACH ROW EXECUTE FUNCTION duplicate_service();""")
    before = state(settings)
    key = uuid4()
    with pytest.raises(DBAPIError) as error:
        call(factory, key)
    assert error.value.orig.sqlstate == '23505'
    assert error.value.orig.diag.constraint_name == 'services_name_key'
    assert execute(settings, 'SELECT last_value FROM retry_probe')[0]['last_value'] == 1
    assert state(settings) == before
    execute(settings, 'DROP TRIGGER duplicate_service ON vehicles')
    assert call(factory, key)['status'] == 'active'


def test_catalog_is_refreshed_after_waiting_for_share_lock(rental_database):
    from app.orm import Tariff

    factory, settings = rental_database
    ready, proceed = Event(), Event()
    pids = []

    def start_with_cached_tariff():
        try:
            with operation(factory, 2) as session:
                cached = session.get(Tariff, 1)
                assert cached.enabled
                pids.append(session.scalar(text('SELECT pg_backend_pid()')))
                ready.set()
                assert proceed.wait(timeout=10)
                return start_rental(session, 2, 1, 1, [1, 2], 'SALE', uuid4())
        except ApiError as error:
            return error

    before = state(settings)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(start_with_cached_tariff)
        assert ready.wait(timeout=10)
        with psycopg.connect(**settings.connection_kwargs()) as blocker:
            blocker.execute('UPDATE tariffs SET enabled=false WHERE id=1')
            proceed.set()
            deadline = time.monotonic() + 5
            while True:
                if execute(settings, "SELECT count(*) AS n FROM pg_stat_activity WHERE pid=ANY(%s) AND wait_event_type='Lock'", (pids,))[0]['n']:
                    break
                assert time.monotonic() < deadline, 'start never waited for tariff lock'
                time.sleep(0.01)
            # Commit the catalogue change while start is waiting on FOR SHARE.
        result = future.result(timeout=10)
    assert isinstance(result, ApiError) and result.code == 'TARIFF_UNAVAILABLE'
    assert state(settings) == before
