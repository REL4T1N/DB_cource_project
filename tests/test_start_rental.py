"""Проверки контракта старта на PostgreSQL; check() откатывает каждый сценарий."""
import json

import pytest


KEY = '11111111-1111-1111-1111-111111111111'
CALL = f"SELECT * FROM start_rental(2,1,1,ARRAY[2,1]::bigint[],' sale ', '{KEY}');"
SETUP = """
UPDATE users SET verification_status='verified' WHERE id=2;
INSERT INTO driving_licenses(user_id,driving_license_id,issue_date,expiration_date)
VALUES(2,'TEST-LICENSE',(clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date-1,
       (clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date+1);
INSERT INTO license_categories VALUES(1,'B');
INSERT INTO services(name,price) VALUES('Seat',80),('Insurance',20);
INSERT INTO promocodes(code,percent,valid_from,valid_until)
VALUES('SALE',10,clock_timestamp()-interval '1 day',clock_timestamp()+interval '1 day');
INSERT INTO user_promocodes(user_id,promocode_id,assigned_at)
VALUES(2,1,clock_timestamp()-interval '1 hour');
"""


def assert_error(check, setup, call, code, field):
    call = call.replace('SELECT * FROM start_rental', 'PERFORM * FROM start_rental')
    # Подтранзакция перехватывает исключение и проверяет код, SQLSTATE и поле ошибки.
    return check(SETUP + setup + f"""
    DO $test$ DECLARE msg text; state text; detail text;
    BEGIN
        BEGIN
            {call}
            RAISE EXCEPTION 'expected failure';
        EXCEPTION WHEN OTHERS THEN
            GET STACKED DIAGNOSTICS msg=MESSAGE_TEXT,state=RETURNED_SQLSTATE,detail=PG_EXCEPTION_DETAIL;
            IF msg IS DISTINCT FROM '{code}' OR state IS DISTINCT FROM 'P0001' OR detail::jsonb->>'field' IS DISTINCT FROM '{field}' THEN
                RAISE EXCEPTION 'unexpected error: % % %',state,msg,detail;
            END IF;
        END;
    END $test$;
    SELECT (SELECT count(*) FROM rentals WHERE user_id=2),
           (SELECT status FROM vehicles WHERE id=1),
           (SELECT count(*) FROM user_promocodes WHERE used_at IS NOT NULL),
           (SELECT count(*) FROM payments);
    """).splitlines()[-1]


def test_start_success_snapshots_and_audit(check):
    result = check(SETUP + CALL.replace('SELECT *', 'SELECT row_to_json(s)').replace(';', ' s;') + """
    SELECT start_payload FROM rentals WHERE user_id=2;
    SELECT v.status,up.rental_id=r.id,up.used_at=r.start_time,
           (SELECT count(*) FROM payments),
           (SELECT count(*) FROM audit_log WHERE entity='rentals' AND actor_id=2 AND action='INSERT')
    FROM rentals r JOIN vehicles v ON v.id=r.vehicle_id JOIN user_promocodes up ON up.rental_id=r.id;
    """).splitlines()
    snapshot = json.loads(result[0])
    assert snapshot['status'] == 'active'
    assert snapshot['selected_tariff_id'] == snapshot['selected_vehicle_id'] == 1
    assert snapshot['start_km'] == 60 and snapshot['start_fuel'] == 50
    assert snapshot['billing_mode'] == 'minute' and snapshot['unit_rate'] == 10
    assert snapshot['discount_pct'] == 10
    assert snapshot['service_snapshots'] == [dict(service_id=1, unit_price=80), dict(service_id=2, unit_price=20)]
    assert json.loads(result[1]) == dict(vehicle_id=1, tariff_id=1, service_ids=[1, 2], promo_code='SALE')
    assert result[2] == 'rented|t|t|3|1'


@pytest.mark.parametrize('setup,call,code,field', [
    ('', CALL.replace('(2,1,1,', '(999,1,1,'), 'NOT_FOUND', 'actor_id'),
    ("UPDATE users SET role='admin',verification_status=NULL WHERE id=2;", CALL, 'FORBIDDEN', 'actor_id'),
    *[(f"UPDATE users SET verification_status='{s}' WHERE id=2;", CALL, 'DRIVER_NOT_ELIGIBLE', 'verification_status')
      for s in ['pending','rejected','blocked']],
    ("UPDATE users SET birth_date=(clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date-interval '18 years'+interval '1 day' WHERE id=2;", CALL, 'DRIVER_NOT_ELIGIBLE', 'driving_license'),
    ('DELETE FROM license_categories; DELETE FROM driving_licenses;', CALL, 'DRIVER_NOT_ELIGIBLE', 'driving_license'),
    ("UPDATE driving_licenses SET issue_date=issue_date+2,expiration_date=expiration_date+2;", CALL, 'DRIVER_NOT_ELIGIBLE', 'driving_license'),
    ("UPDATE driving_licenses SET issue_date=issue_date-10,expiration_date=issue_date;", CALL, 'DRIVER_NOT_ELIGIBLE', 'driving_license'),
    ("UPDATE license_categories SET category='A';", CALL, 'DRIVER_NOT_ELIGIBLE', 'driving_license'),
    ('', CALL.replace('(2,1,1,', '(2,999,1,'), 'NOT_FOUND', 'vehicle_id'),
    *[(f"UPDATE vehicles SET status='{s}';", CALL, 'VEHICLE_UNAVAILABLE', 'vehicle_id') for s in ['rented','maintenance']],
    ("UPDATE vehicles SET status='maintenance',fuel_level=14;", CALL, 'VEHICLE_UNAVAILABLE', 'vehicle_id'),
    ("INSERT INTO maintenance(vehicle_id,origin,reason,opened_at) VALUES(1,'auto_low_fuel','low_fuel',now());", CALL, 'VEHICLE_UNAVAILABLE', 'vehicle_id'),
    ('', CALL.replace('(2,1,1,', '(2,1,NULL,'), 'TARIFF_REQUIRED', 'tariff_id'),
    ('', CALL.replace('(2,1,1,', '(2,1,999,'), 'TARIFF_NOT_FOUND', 'tariff_id'),
    ('UPDATE tariffs SET enabled=false;', CALL, 'TARIFF_UNAVAILABLE', 'tariff_id'),
    ('UPDATE services SET enabled=false WHERE id=1;', CALL, 'INVALID_SERVICES', 'service_ids'),
    ('', CALL.replace('ARRAY[2,1]', 'ARRAY[99]'), 'INVALID_SERVICES', 'service_ids'),
    ('', CALL.replace('ARRAY[2,1]', 'ARRAY[1,1]'), 'DUPLICATE_SERVICES', 'service_ids'),
    ('', CALL.replace('ARRAY[2,1]', 'ARRAY[[1,2]]'), 'INVALID_SERVICES', 'service_ids'),
    ('', CALL.replace('ARRAY[2,1]', 'ARRAY[NULL,1]'), 'INVALID_SERVICES', 'service_ids'),
    ('', CALL.replace(f"'{KEY}'", 'NULL'), 'REQUEST_KEY_REQUIRED', 'request_key'),
    ('', CALL.replace(' sale ', 'unknown'), 'INVALID_PROMOCODE', 'promo_code'),
    ('DELETE FROM user_promocodes;', CALL, 'INVALID_PROMOCODE', 'promo_code'),
    ('UPDATE promocodes SET enabled=false;', CALL, 'INVALID_PROMOCODE', 'promo_code'),
    ("UPDATE promocodes SET valid_from=clock_timestamp()+interval '1 hour';", CALL, 'INVALID_PROMOCODE', 'promo_code'),
    ("UPDATE promocodes SET valid_until=clock_timestamp()-interval '1 second';", CALL, 'INVALID_PROMOCODE', 'promo_code'),
    ("UPDATE user_promocodes SET assigned_at=clock_timestamp()+interval '1 hour';", CALL, 'INVALID_PROMOCODE', 'promo_code'),
    ("UPDATE user_promocodes SET rental_id=1,used_at=now(),user_id=1;", CALL, 'INVALID_PROMOCODE', 'promo_code'),
    ("""INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,end_time,status,start_km,end_km,distance_km,
       start_fuel,end_fuel,billing_mode,unit_rate,price,start_key,finish_key,start_payload,finish_payload)
       VALUES(2,1,1,now(),now(),'completed',60,60,0,50,50,'minute',10,10,
       gen_random_uuid(),gen_random_uuid(),'{}','{}');""", CALL, 'OUTSTANDING_DEBT', 'actor_id'),
])
def test_start_rejections(check, setup, call, code, field):
    vehicle_status = 'maintenance' if "status='maintenance'" in setup else 'rented' if "status='rented'" in setup else 'available'
    assert assert_error(check, setup, call, code, field).split('|') == [
        '1' if code == 'OUTSTANDING_DEBT' else '0', vehicle_status,
        '1' if 'used_at=now()' in setup else '0', '3']


def test_active_rental_and_used_promo(check):
    # Блокировка клиента упорядочивает старты даже с разными ключами.
    assert assert_error(check, CALL, CALL.replace(KEY, '22222222-2222-2222-2222-222222222222'),
                        'ACTIVE_RENTAL', 'actor_id') == '1|rented|1|3'


FINISH = """
UPDATE rentals SET status='completed',end_time=clock_timestamp(),end_km=start_km,distance_km=0,
    end_fuel=start_fuel,price=10,finish_key=gen_random_uuid(),finish_payload='{}' WHERE user_id=2;
UPDATE vehicles SET status='available';
"""


def test_replay_preserves_start_after_completion_and_catalog_changes(check):
    result = check(SETUP + "CREATE TEMP TABLE original AS " + CALL + FINISH + """
    UPDATE tariffs SET unit_rate=99,billing_mode='km',enabled=false;
    UPDATE services SET price=999,enabled=false;
    UPDATE promocodes SET percent=99,enabled=false;
    UPDATE users SET verification_status='blocked' WHERE id=2;
    UPDATE vehicles SET kilometrage=100,fuel_level=75;
    CREATE TEMP TABLE replay AS
    """ + CALL.replace('ARRAY[2,1]', 'ARRAY[1,2]').replace(' sale ', 'SALE') + """
    SELECT to_jsonb(o)=to_jsonb(r) FROM original o CROSS JOIN replay r;
    SELECT count(*) FROM rentals WHERE user_id=2;
    SELECT status FROM rentals WHERE user_id=2;
    """)
    assert result.splitlines() == ['t', '1', 'completed']


@pytest.mark.parametrize('changed', [
    CALL.replace('(2,1,1,','(2,999,1,'), CALL.replace('(2,1,1,','(2,1,999,'),
    CALL.replace('ARRAY[2,1]', 'ARRAY[1]'), CALL.replace(' sale ', 'other'),
])
def test_key_reused(check, changed):
    assert assert_error(check, CALL + FINISH, changed, 'KEY_REUSED', 'request_key') == '1|available|1|3'


def test_promo_cannot_be_used_twice(check):
    assert assert_error(check, CALL + FINISH + "INSERT INTO payments(rental_id,amount,status,attempted_at,request_key) SELECT id,10,'succeeded',now(),gen_random_uuid() FROM rentals WHERE user_id=2;",
                        CALL.replace(KEY, '22222222-2222-2222-2222-222222222222'),
                        'INVALID_PROMOCODE', 'promo_code') == '1|available|1|4'


def test_rollback_after_all_start_writes_and_retry(check):
    # Сбой последней записи откатывает уже сохранённые аренду, услуги, промокод и аудит.
    result = check(SETUP + """
    CREATE FUNCTION fail_vehicle() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'injected technical failure'; END $$;
    CREATE TRIGGER fail_vehicle BEFORE UPDATE ON vehicles FOR EACH ROW EXECUTE FUNCTION fail_vehicle();
    DO $test$ BEGIN BEGIN
    """ + CALL.replace('SELECT * FROM', 'PERFORM * FROM') + """
        EXCEPTION WHEN raise_exception THEN
            IF SQLERRM <> 'injected technical failure' THEN RAISE; END IF;
        END;
    END $test$;
    SELECT (SELECT count(*) FROM rentals WHERE user_id=2),
           (SELECT count(*) FROM rental_services),
           (SELECT count(*) FROM user_promocodes WHERE used_at IS NOT NULL),
           (SELECT count(*) FROM audit_log WHERE actor_id=2),
           (SELECT status FROM vehicles);
    DROP TRIGGER fail_vehicle ON vehicles;
    """ + CALL + "SELECT count(*) FROM rentals WHERE user_id=2;")
    assert result.splitlines()[0] == '0|0|0|0|available'
    assert result.splitlines()[-1] == '1'


@pytest.mark.parametrize('services,promo', [('NULL','NULL'), ("'{}'::bigint[]", "' '")])
def test_optional_parameters_and_boundary_eligibility(check, services, promo):
    result = check(SETUP + """
    SET LOCAL TIME ZONE 'Pacific/Honolulu';
    UPDATE users SET birth_date=(clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date-interval '18 years' WHERE id=2;
    UPDATE driving_licenses SET expiration_date=(clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date;
    UPDATE vehicles SET fuel_level=15;
    """ + f"SELECT discount_pct,service_snapshots,start_fuel FROM start_rental(2,1,1,{services},{promo},'{KEY}');")
    assert result == '0.00|[]|15'


def test_upgrade_from_previously_applied_functions(monkeypatch):
    from uuid import uuid4
    from db import SQL, run
    from migrate import FUNCTION_UPDATES, MIGRATIONS, migrate
    schema = 'start_upgrade_' + uuid4().hex
    run(f'CREATE SCHEMA {schema};')
    try:
        monkeypatch.setenv('PGOPTIONS', f'-c search_path={schema}')
        # Прежняя версия содержала семь миграций, но в 08 была только calculate_price.
        scripts = []
        pre_cutover = MIGRATIONS[:MIGRATIONS.index("41_operation_views.sql")]
        for filename in pre_cutover:
            source = (SQL / filename).read_text()
            if filename == '08_functions.sql':
                source = source.split('CREATE OR REPLACE FUNCTION start_rental(')[0]
            scripts.append(source)
        run('CREATE TABLE schema_migrations(version text PRIMARY KEY);' + '\n'.join(scripts) +
            '\n'.join(f"INSERT INTO schema_migrations VALUES('{f}');" for f in pre_cutover))
        migrate()
        migrate()
        assert run("SELECT count(*) FROM pg_proc WHERE pronamespace=current_schema()::regnamespace AND proname='start_rental';", tuples=True).strip() == '1'
        assert run('SELECT count(*) FROM schema_migrations;', tuples=True).strip() == str(len(MIGRATIONS) + len(FUNCTION_UPDATES))
    finally:
        run(f'DROP SCHEMA {schema} CASCADE;')


@pytest.mark.parametrize('first_sql,second_sql,expected', [
    (CALL, CALL, None),
    (CALL, CALL.replace('ARRAY[2,1]', 'ARRAY[1]'), 'KEY_REUSED'),
    (CALL, CALL.replace(KEY, '22222222-2222-2222-2222-222222222222'), 'ACTIVE_RENTAL'),
    (CALL, f"SELECT * FROM start_rental(1,1,1,NULL,NULL,'{KEY}');", 'VEHICLE_UNAVAILABLE'),
    ("UPDATE vehicles SET status='maintenance';", CALL, 'VEHICLE_UNAVAILABLE'),
    ('UPDATE tariffs SET enabled=false;', CALL, 'TARIFF_UNAVAILABLE'),
    ('UPDATE services SET enabled=false WHERE id=1;', CALL, 'INVALID_SERVICES'),
    ('UPDATE promocodes SET enabled=false;', CALL, 'INVALID_PROMOCODE'),
    ("UPDATE users SET verification_status='blocked' WHERE id=2;", CALL, 'DRIVER_NOT_ELIGIBLE'),
])
def test_concurrent_start_waits_and_rereads(first_sql, second_sql, expected):
    """Проверяем ожидание вторым соединением блокировки незавершённой транзакции."""
    import os
    import select
    import subprocess
    import time
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4
    from db import SQL, run
    from conftest import ROOT
    from migrate import MIGRATIONS

    schema = 'start_race_' + uuid4().hex
    app_name = schema + '_waiter'
    run(f'CREATE SCHEMA {schema}; SET search_path={schema};' +
        '\n'.join((SQL / f).read_text() for f in MIGRATIONS) +
        (ROOT / 'tests/control.sql').read_text() + SETUP + """
        UPDATE users SET verification_status='verified' WHERE id=1;
        INSERT INTO driving_licenses(user_id,driving_license_id,issue_date,expiration_date)
        VALUES(1,'OTHER',current_date-1,current_date+1);
        INSERT INTO license_categories VALUES(2,'B');
        """)
    process = subprocess.Popen([os.environ.get('PSQL','psql'), '-X', '-qAt', '-v', 'ON_ERROR_STOP=1'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               bufsize=0)
    try:
        process.stdin.write(f"BEGIN; SET LOCAL search_path={schema};\n{first_sql}\n\\echo READY\n".encode())
        process.stdin.flush()
        # Маркер подтверждает получение первой блокировки без ожидания фиксированного времени.
        first_output = []
        while True:
            assert select.select([process.stdout], [], [], 10)[0], 'first session did not acquire locks'
            line = process.stdout.readline().decode().strip()
            if line == 'READY':
                break
            assert line, process.stderr.read() if process.poll() is not None else 'first session ended'
            first_output.append(line)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run,
                f"BEGIN; SET LOCAL search_path={schema}; SET LOCAL statement_timeout='10s'; "
                f"SET LOCAL application_name='{app_name}'; {second_sql} COMMIT;", tuples=True)
            try:
                deadline = time.monotonic() + 5
                while run(f"SELECT EXISTS(SELECT FROM pg_stat_activity WHERE application_name='{app_name}' AND wait_event_type='Lock');",
                          tuples=True).strip() != 't':
                    assert time.monotonic() < deadline, 'second session did not wait for row lock'
                    assert not future.done(), 'second session returned before lock release'
                    time.sleep(0.02)
            finally:
                process.stdin.write(b'COMMIT;\n\\q\n')
                process.stdin.flush()
                process.wait(timeout=10)
            if expected:
                with pytest.raises(RuntimeError, match=expected):
                    future.result(timeout=10)
            else:
                assert future.result(timeout=10).strip() == first_output[0]
        count = run(f'SET search_path={schema}; SELECT count(*) FROM rentals WHERE user_id=2;', tuples=True).strip()
        assert count == ('1' if first_sql == CALL else '0')
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        run(f'DROP SCHEMA {schema} CASCADE;')


def test_replay_checks_role_before_key(check):
    assert assert_error(check, CALL + "UPDATE users SET role='admin',verification_status=NULL WHERE id=2;",
                        CALL, 'FORBIDDEN', 'actor_id') == '1|rented|1|3'


def test_kilometer_tariff_is_explicit(check):
    assert check(SETUP + "INSERT INTO tariffs(name,billing_mode,unit_rate) VALUES('Distance','km',4);" +
                 f"SELECT selected_tariff_id,billing_mode,unit_rate FROM start_rental(2,1,2,NULL,NULL,'{KEY}');") == '2|km|4.00'


def test_two_clients_start_same_vehicle_at_barrier():
    """Две независимые сессии открыты до барьера, затем одновременно вызывают start."""
    import os
    import select
    import subprocess
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4
    from db import SQL, run
    from conftest import ROOT
    from migrate import MIGRATIONS

    schema = 'barrier_race_' + uuid4().hex
    run(f'CREATE SCHEMA {schema}; SET search_path={schema};' +
        '\n'.join((SQL / f).read_text() for f in MIGRATIONS) +
        (ROOT / 'tests/control.sql').read_text() + SETUP + """
        UPDATE users SET verification_status='verified' WHERE id=1;
        INSERT INTO driving_licenses(user_id,driving_license_id,issue_date,expiration_date)
        VALUES(1,'BARRIER',current_date-1,current_date+1);
        INSERT INTO license_categories VALUES(2,'B');
        """)
    barrier = threading.Barrier(2, timeout=15)

    def client(actor):
        proc = subprocess.Popen([os.environ.get('PSQL','psql'), '-X', '-qAt', '-v', 'ON_ERROR_STOP=1'],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            proc.stdin.write(f"BEGIN; SET LOCAL search_path={schema}; SET LOCAL statement_timeout='10s';\n\\echo READY\n".encode())
            proc.stdin.flush()
            assert select.select([proc.stdout], [], [], 10)[0], 'session not ready'
            assert proc.stdout.readline().strip() == b'READY'
            barrier.wait()
            out, err = proc.communicate(f"SELECT status FROM start_rental({actor},1,1,ARRAY[1,2]::bigint[],NULL,'{uuid4()}'); COMMIT;".encode(), timeout=15)
            if proc.returncode:
                assert b'VEHICLE_UNAVAILABLE' in err, err.decode()
                return 'conflict'
            assert out.strip() == b'active'
            return 'success'
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(client, [1, 2]))
        assert sorted(results) == ['conflict', 'success']
        assert run(f"SET search_path={schema};" + """
            SELECT (SELECT count(*) FROM rentals WHERE status='active'),
                   (SELECT status FROM vehicles WHERE id=1),
                   (SELECT count(*) FROM rental_services),
                   (SELECT count(*) FROM user_promocodes WHERE used_at IS NOT NULL),
                   (SELECT count(*) FROM payments),
                   (SELECT count(*) FROM audit_log WHERE entity='rentals' AND action='INSERT' AND actor_id IS NOT NULL);
            """, tuples=True).strip() == '1|rented|2|0|3|1'
    finally:
        run(f'DROP SCHEMA {schema} CASCADE;')
