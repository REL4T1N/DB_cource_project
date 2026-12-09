"""Транзакционные операции возврата, оплаты и ТО на настоящем PostgreSQL."""
import json

import pytest

from test_start_rental import SETUP

K1 = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
K2 = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
K3 = 'cccccccc-cccc-cccc-cccc-cccccccccccc'
START = SETUP + f"""
UPDATE tariffs SET billing_mode='km',unit_rate=4 WHERE id=1;
CREATE TEMP TABLE started AS SELECT * FROM start_rental(2,1,1,ARRAY[1,2]::bigint[],'SALE','{K1}');
INSERT INTO users(full_name,phone,email,birth_date,password_hash,role,verification_status)
VALUES('Администратор','+73333333333','admin@test.local','1990-01-01','disabled','admin',NULL);
"""
ADMIN = "UPDATE users SET role='admin',verification_status=NULL WHERE id=1;"
FINISH = f"SELECT * FROM finish_rental(2,4,70,14::smallint,'{K1}');"
RETRY = f"SELECT * FROM retry_payment(2,4,'{K2}');"
OPEN = f"SELECT * FROM open_maintenance(1,1,' осмотр ','{K1}');"
CLOSE = f"SELECT * FROM close_maintenance(1,1,70,15::smallint,'{K2}');"
DECLINE = 'UPDATE payment_simulator_config SET decline=true;'


def error_sql(call, code, field):
    return f"""
    DO $test$ DECLARE msg text; state text; detail text;
    BEGIN
        BEGIN
            {call.replace('SELECT * FROM', 'PERFORM * FROM')}
            RAISE EXCEPTION 'ожидалась ошибка';
        EXCEPTION WHEN OTHERS THEN
            GET STACKED DIAGNOSTICS msg=MESSAGE_TEXT,state=RETURNED_SQLSTATE,detail=PG_EXCEPTION_DETAIL;
            IF msg IS DISTINCT FROM '{code}' OR state <> 'P0001'
               OR detail::jsonb->>'field' IS DISTINCT FROM '{field}' THEN
                RAISE EXCEPTION 'неожиданная ошибка: % % %',state,msg,detail;
            END IF;
        END;
    END $test$;
    """


def capture(name, call):
    return f'CREATE TEMP TABLE {name} AS ' + call


@pytest.mark.parametrize('fuel', [0, 14, 15, 100])
@pytest.mark.parametrize('decline', [False, True])
def test_finish_snapshots_payment_fuel_and_audit(check, fuel, decline):
    result = check(START + (DECLINE if decline else '') + """
        UPDATE users SET verification_status='blocked' WHERE id=2;
        UPDATE driving_licenses SET issue_date=issue_date-10,expiration_date=issue_date WHERE user_id=2;
        UPDATE tariffs SET unit_rate=99,enabled=false;
        UPDATE services SET price=900,enabled=false;
        UPDATE promocodes SET percent=99,enabled=false;
        """ + capture('finished', FINISH.replace('14::', f'{fuel}::')) + """
        SELECT row_to_json(f) FROM finished f;
        SELECT v.kilometrage,v.fuel_level,v.status,
            (SELECT count(*) FROM maintenance),
            (SELECT count(*) FROM payments WHERE rental_id=4),
            (SELECT count(*) FROM audit_log WHERE entity='rentals' AND entity_id=4 AND action='UPDATE' AND actor_id=2),
            (SELECT count(*) FROM audit_log WHERE entity='vehicles' AND entity_id=1 AND action='UPDATE' AND actor_id=2)
        FROM vehicles v WHERE v.id=1;
        SELECT source_rental_id,origin,reason FROM maintenance;
        """).splitlines()
    snapshot = json.loads(result[0])
    assert snapshot['finished_rental_id'] == 4
    assert snapshot['status'] == 'completed'
    assert snapshot['distance_km'] == 10
    assert snapshot['final_km'] == 70 and snapshot['final_fuel'] == fuel
    assert snapshot['price'] == 136
    assert snapshot['payment_status'] == ('failed' if decline else 'succeeded')
    assert snapshot['debt'] == (136 if decline else 0)
    assert snapshot['payment_id'] == 4
    assert snapshot['vehicle_status'] == ('maintenance' if fuel < 15 else 'available')
    assert snapshot['maintenance_id'] == (1 if fuel < 15 else None)
    assert result[1] == f"70|{fuel}|{snapshot['vehicle_status']}|{int(fuel < 15)}|1|1|2"
    assert result[2:] == (['4|auto_low_fuel|low_fuel'] if fuel < 15 else [])


@pytest.mark.parametrize('decline', [False, True])
def test_zero_price_always_successful(check, decline):
    result = check(START + (DECLINE if decline else '') + """
    DELETE FROM rental_services WHERE rental_id=4;
    """ + capture('finished', FINISH.replace(',70,', ',60,')) +
        'SELECT price,payment_status,debt FROM finished;')
    assert result == '0.00|succeeded|0'


def test_finish_replay_survives_payment_maintenance_and_next_trip(check):
    result = check(START + DECLINE + capture('original', FINISH) + """
    UPDATE payment_simulator_config SET decline=false;
    """ + RETRY + f"SELECT * FROM close_maintenance(3,1,75,80::smallint,'{K2}');" + """
    UPDATE users SET verification_status='verified' WHERE id=2;
    """ + f"SELECT * FROM start_rental(2,1,1,NULL,NULL,'{K3}');" +
        capture('replayed', FINISH) + """
    SELECT (SELECT row_to_json(o)::jsonb FROM original o)=(SELECT row_to_json(r)::jsonb FROM replayed r),
        (SELECT count(*) FROM payments WHERE rental_id=4),
        (SELECT count(*) FROM maintenance),
        (SELECT status FROM vehicles WHERE id=1),
        (SELECT debt FROM replayed);
    """).splitlines()[-1]
    assert result == 't|2|1|rented|136.00'


@pytest.mark.parametrize('setup,call,code,field', [
    ('', FINISH.replace('(2,4,', '(999,4,'), 'NOT_FOUND', 'actor_id'),
    ('', FINISH.replace('(2,4,', '(3,4,'), 'FORBIDDEN', 'actor_id'),
    ('', FINISH.replace('(2,4,', '(1,4,'), 'NOT_FOUND', 'rental_id'),
    ('', FINISH.replace('(2,4,', '(2,999,'), 'NOT_FOUND', 'rental_id'),
    ('', FINISH.replace(f"'{K1}'", 'NULL'), 'REQUEST_KEY_REQUIRED', 'request_key'),
    *[('', FINISH.replace(',70,', f',{km},'), 'INVALID_ODOMETER', 'end_km') for km in ['NULL', '-1', '59']],
    *[('', FINISH.replace('14::smallint', fuel), 'INVALID_FUEL', 'end_fuel') for fuel in ['NULL', '-1::smallint', '101::smallint']],
    ('UPDATE vehicles SET kilometrage=71;', FINISH, 'INVALID_ODOMETER', 'end_km'),
    (FINISH, FINISH.replace(K1, K2), 'ALREADY_CLOSED', 'rental_id'),
    (FINISH, FINISH.replace(',70,', ',71,'), 'KEY_REUSED', 'request_key'),
    (FINISH, FINISH.replace('14::', '15::'), 'KEY_REUSED', 'request_key'),
    (FINISH, FINISH.replace('(2,4,', '(2,1,'), 'NOT_FOUND', 'rental_id'),
    ('UPDATE vehicles SET status=\'maintenance\';', FINISH, 'VEHICLE_UNAVAILABLE', 'vehicle_id'),
])
def test_finish_errors(check, setup, call, code, field):
    check(START + setup + error_sql(call, code, field))


def test_finish_key_scope_and_access_before_replay(check):
    check(START + FINISH + error_sql(FINISH.replace('(2,4,', '(1,4,'), 'NOT_FOUND', 'rental_id') +
          "UPDATE users SET role='admin',verification_status=NULL WHERE id=2;" +
          error_sql(FINISH, 'FORBIDDEN', 'actor_id'))
    check(START + FINISH.replace('14::', '15::') +
          f"SELECT * FROM start_rental(2,1,1,NULL,NULL,'{K3}');" +
          error_sql(FINISH.replace('(2,4,', '(2,5,'), 'KEY_REUSED', 'request_key'))


def test_retry_attempts_and_original_results(check):
    result = check(START + DECLINE + FINISH + capture('failed', RETRY) +
        'UPDATE payment_simulator_config SET decline=false;' +
        capture('paid', RETRY.replace(K2, K3)) + capture('replay_failed', RETRY) +
        capture('replay_paid', RETRY.replace(K2, K3)) +
        error_sql(RETRY.replace(K2, 'dddddddd-dddd-dddd-dddd-dddddddddddd'), 'ALREADY_PAID', 'rental_id') + """
    SELECT (SELECT row_to_json(f)::jsonb FROM failed f)=(SELECT row_to_json(r)::jsonb FROM replay_failed r),
        (SELECT row_to_json(p)::jsonb FROM paid p)=(SELECT row_to_json(r)::jsonb FROM replay_paid r),
        (SELECT count(*) FROM payments WHERE rental_id=4),
        (SELECT sum(amount) FROM payments WHERE rental_id=4 AND status='succeeded'),
        (SELECT debt FROM failed),(SELECT debt FROM paid);
    """).splitlines()[-1]
    assert result == 't|t|3|136.00|136.00|0'


@pytest.mark.parametrize('setup,call,code,field', [
    ('', RETRY, 'RENTAL_NOT_COMPLETED', 'rental_id'),
    (FINISH, RETRY, 'ALREADY_PAID', 'rental_id'),
    ('', RETRY.replace('(2,4,', '(1,4,'), 'NOT_FOUND', 'rental_id'),
    ('', RETRY.replace('(2,4,', '(3,4,'), 'FORBIDDEN', 'actor_id'),
    ('', RETRY.replace('(2,4,', '(999,4,'), 'NOT_FOUND', 'actor_id'),
    ('', RETRY.replace(f"'{K2}'", 'NULL'), 'REQUEST_KEY_REQUIRED', 'request_key'),
])
def test_retry_errors(check, setup, call, code, field):
    check(START + setup + error_sql(call, code, field))


def test_retry_allowed_when_blocked_and_first_key_replays(check):
    result = check(START + DECLINE + capture('original', FINISH) +
        "UPDATE users SET verification_status='blocked' WHERE id=2;" +
        capture('first', RETRY.replace(K2, K1)) + 'UPDATE payment_simulator_config SET decline=false;' +
        capture('paid', RETRY) + 'SELECT payment_id,status,debt FROM first UNION ALL SELECT payment_id,status,debt FROM paid;')
    assert result.splitlines() == ['4|failed|136.00', '5|succeeded|0']


def test_manual_maintenance_replay_after_close_and_reopen(check):
    result = check(ADMIN + capture('opened', OPEN) + capture('closed', CLOSE) +
        capture('next', OPEN.replace(K1, K3)) + capture('open_replay', OPEN) + capture('close_replay', CLOSE) + """
    SELECT (SELECT row_to_json(o)::jsonb FROM opened o)=(SELECT row_to_json(r)::jsonb FROM open_replay r),
        (SELECT row_to_json(c)::jsonb FROM closed c)=(SELECT row_to_json(r)::jsonb FROM close_replay r),
        (SELECT count(*) FROM maintenance),(SELECT status FROM vehicles WHERE id=1),
        (SELECT kilometrage FROM vehicles WHERE id=1),(SELECT fuel_level FROM vehicles WHERE id=1);
    """)
    assert result == 't|t|2|maintenance|70|15'


@pytest.mark.parametrize('setup,call,code,field', [
    ('', OPEN.replace('(1,1,', '(2,1,'), 'FORBIDDEN', 'actor_id'),
    ('', OPEN.replace('(1,1,', '(999,1,'), 'NOT_FOUND', 'actor_id'),
    ('', OPEN.replace('(1,1,', '(1,999,'), 'NOT_FOUND', 'vehicle_id'),
    ('', OPEN.replace(f"'{K1}'", 'NULL'), 'REQUEST_KEY_REQUIRED', 'request_key'),
    ('', OPEN.replace("' осмотр '", "'  '"), 'REASON_REQUIRED', 'reason'),
    ('', OPEN.replace("' осмотр '", 'NULL'), 'REASON_REQUIRED', 'reason'),
    ("UPDATE vehicles SET status='rented';", OPEN, 'VEHICLE_UNAVAILABLE', 'vehicle_id'),
    (OPEN, OPEN.replace(K1, K3), 'VEHICLE_UNAVAILABLE', 'vehicle_id'),
    (OPEN, OPEN.replace("' осмотр '", "'другое'"), 'KEY_REUSED', 'request_key'),
    (OPEN, OPEN.replace('(1,1,', '(1,999,'), 'KEY_REUSED', 'request_key'),
    (OPEN, CLOSE.replace('(1,1,', '(2,1,'), 'FORBIDDEN', 'actor_id'),
    (OPEN, CLOSE.replace('(1,1,', '(999,1,'), 'NOT_FOUND', 'actor_id'),
    (OPEN, CLOSE.replace('(1,1,', '(1,999,'), 'NOT_FOUND', 'maintenance_id'),
    (OPEN, CLOSE.replace(f"'{K2}'", 'NULL'), 'REQUEST_KEY_REQUIRED', 'request_key'),
    *[(OPEN, CLOSE.replace(',70,', f',{km},'), 'INVALID_ODOMETER', 'end_km') for km in ['NULL', '-1', '59']],
    *[(OPEN, CLOSE.replace('15::smallint', fuel), 'INVALID_FUEL', 'end_fuel') for fuel in ['NULL', '-1::smallint', '101::smallint']],
    *[(OPEN, CLOSE.replace('15::', f'{fuel}::'), 'FUEL_TOO_LOW', 'end_fuel') for fuel in [0, 14]],
    (OPEN + CLOSE, CLOSE.replace(K2, K3), 'ALREADY_CLOSED', 'maintenance_id'),
    (OPEN + CLOSE, CLOSE.replace(',70,', ',71,'), 'KEY_REUSED', 'request_key'),
    (OPEN + CLOSE, CLOSE.replace('15::', '16::'), 'KEY_REUSED', 'request_key'),
    (OPEN + CLOSE, CLOSE.replace('(1,1,', '(1,999,'), 'KEY_REUSED', 'request_key'),
])
def test_maintenance_errors(check, setup, call, code, field):
    check(ADMIN + setup + error_sql(call, code, field))


@pytest.mark.parametrize('operation', ['finish', 'retry', 'open', 'close'])
def test_technical_failure_rolls_back_every_write_and_key(check, operation):
    setup, call, target = {
        'finish': (START, FINISH, 'maintenance'),
        'retry': (START + DECLINE + FINISH, RETRY, 'payments'),
        'open': (ADMIN, OPEN, 'vehicles'),
        'close': (ADMIN + OPEN, CLOSE, 'vehicles'),
    }[operation]
    result = check(setup + """
    CREATE TEMP TABLE before AS SELECT
        (SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM rentals r) rentals,
        (SELECT jsonb_agg(to_jsonb(v) ORDER BY id) FROM vehicles v) vehicles,
        (SELECT jsonb_agg(to_jsonb(p) ORDER BY id) FROM payments p) payments,
        (SELECT jsonb_agg(to_jsonb(m) ORDER BY id) FROM maintenance m) maintenance,
        (SELECT jsonb_agg(to_jsonb(a) ORDER BY id) FROM audit_log a) audit;
    CREATE FUNCTION fail_write() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='технический сбой'; END $$;
    """ + f'CREATE TRIGGER fail_write BEFORE INSERT OR UPDATE ON {target} FOR EACH ROW EXECUTE FUNCTION fail_write();' + f"""
    DO $test$ BEGIN
        BEGIN
            {call.replace('SELECT * FROM', 'PERFORM * FROM')}
            RAISE EXCEPTION 'ожидался сбой';
        EXCEPTION WHEN SQLSTATE 'XX000' THEN NULL;
        END;
    END $test$;
    SELECT rentals IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM rentals r),
        vehicles IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(v) ORDER BY id) FROM vehicles v),
        payments IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(p) ORDER BY id) FROM payments p),
        maintenance IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(m) ORDER BY id) FROM maintenance m),
        audit IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(a) ORDER BY id) FROM audit_log a) FROM before;
    DROP TRIGGER fail_write ON {target};
    """ + call)
    assert 't|t|t|t|t' in result.splitlines()


def test_simulator_permissions_zero_and_search_path(check):
    result = check("""
    CREATE TEMP TABLE payment_simulator_config(singleton boolean,decline boolean);
    INSERT INTO pg_temp.payment_simulator_config VALUES(true,true);
    SELECT simulate_payment(10),simulate_payment(0),
        NOT EXISTS(SELECT FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a
            WHERE c.oid=format('%I.payment_simulator_config',current_schema())::regclass AND a.grantee=0);
    """)
    assert result == 'succeeded|succeeded|t'


def test_simulator_cannot_be_changed_by_api_role(check):
    from uuid import uuid4
    role = 'simulator_test_' + uuid4().hex
    result = check(f"""
    CREATE ROLE {role};
    DO $grant$ BEGIN
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO {role}',current_schema());
    END $grant$;
    SET LOCAL ROLE {role};
    DO $test$ BEGIN
        BEGIN
            UPDATE payment_simulator_config SET decline=true;
            RAISE EXCEPTION 'ожидался запрет';
        EXCEPTION WHEN insufficient_privilege THEN NULL;
        END;
    END $test$;
    DO $test$ BEGIN
        PERFORM simulate_payment(10);
        RAISE EXCEPTION 'expected simulator EXECUTE to be denied';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END $test$;
    RESET ROLE;
    SELECT simulate_payment(10), decline FROM payment_simulator_config;
    """)
    assert result.splitlines()[-1] == 'succeeded|f'


@pytest.mark.parametrize('setup,first,second,expected', [
    (START, FINISH, FINISH, None),
    (START, FINISH, FINISH.replace(',70,', ',71,'), 'KEY_REUSED'),
    (START, FINISH, FINISH.replace(K1, K2), 'ALREADY_CLOSED'),
    (START, 'UPDATE vehicles SET kilometrage=71;', FINISH, 'INVALID_ODOMETER'),
    (START + DECLINE + FINISH, RETRY, RETRY, None),
    (START + DECLINE + FINISH + 'UPDATE payment_simulator_config SET decline=false;',
     RETRY, RETRY.replace(K2, K3), 'ALREADY_PAID'),
    (ADMIN, OPEN, OPEN, None),
    (ADMIN, OPEN, OPEN.replace(K1, K2), 'VEHICLE_UNAVAILABLE'),
    (ADMIN, "UPDATE vehicles SET status='rented';", OPEN, 'VEHICLE_UNAVAILABLE'),
    (ADMIN + OPEN, CLOSE, CLOSE, None),
    (ADMIN + OPEN, CLOSE, CLOSE.replace(K2, K3), 'ALREADY_CLOSED'),
    (ADMIN + OPEN, 'UPDATE vehicles SET kilometrage=71;', CLOSE, 'INVALID_ODOMETER'),
])
def test_concurrent_operations_wait_and_reread(setup, first, second, expected):
    """Второй сеанс действительно ждёт блокировку, затем читает зафиксированное состояние."""
    import os
    import select
    import subprocess
    import time
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4

    from conftest import ROOT
    from db import SQL, run
    from migrate import MIGRATIONS

    schema = 'operations_race_' + uuid4().hex
    app_name = schema + '_waiter'
    run(f'CREATE SCHEMA {schema}; SET search_path={schema};' +
        '\n'.join((SQL / f).read_text() for f in MIGRATIONS) +
        (ROOT / 'tests/control.sql').read_text() + setup)
    process = subprocess.Popen([os.environ.get('PSQL', 'psql'), '-X', '-qAt', '-v', 'ON_ERROR_STOP=1'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    try:
        process.stdin.write(f'BEGIN; SET LOCAL search_path={schema};\n{first}\n\\echo READY\n'.encode())
        process.stdin.flush()
        original = []
        while True:
            assert select.select([process.stdout], [], [], 10)[0], 'первый сеанс не получил блокировки'
            line = process.stdout.readline().decode().strip()
            if line == 'READY':
                break
            assert line, process.stderr.read() if process.poll() is not None else 'первый сеанс завершился'
            original.append(line)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run,
                f"BEGIN; SET LOCAL search_path={schema}; SET LOCAL statement_timeout='10s'; "
                f"SET LOCAL application_name='{app_name}'; {second} COMMIT;", tuples=True)
            try:
                deadline = time.monotonic() + 5
                while run(f"SELECT EXISTS(SELECT FROM pg_stat_activity WHERE application_name='{app_name}' AND wait_event_type='Lock');",
                          tuples=True).strip() != 't':
                    assert time.monotonic() < deadline, 'второй сеанс не ждёт блокировку'
                    assert not future.done(), 'второй сеанс завершился до освобождения блокировки'
                    time.sleep(0.02)
            finally:
                process.stdin.write(b'COMMIT;\n\\q\n')
                process.stdin.flush()
                process.wait(timeout=10)
            if expected:
                with pytest.raises(RuntimeError, match=expected):
                    future.result(timeout=10)
            else:
                assert future.result(timeout=10).strip() == original[0]
        assert run(f"SET search_path={schema}; SELECT count(*) FROM payments WHERE rental_id=4;", tuples=True).strip() == (
            '2' if 'retry_payment' in first else '1' if 'finish_rental' in first else '0')
        assert run(f"SET search_path={schema}; SELECT count(*) FROM maintenance;", tuples=True).strip() == (
            '1' if 'maintenance' in first or 'finish_rental' in first or 'retry_payment' in first or 'close_maintenance' in second else '0')
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        run(f'DROP SCHEMA {schema} CASCADE;')


def test_upgrade_from_start_rental_preserves_data_and_repeats(monkeypatch):
    from uuid import uuid4
    from conftest import ROOT
    from db import SQL, run
    from migrate import FUNCTION_UPDATES, MIGRATIONS, migrate

    schema = 'operations_upgrade_' + uuid4().hex
    run(f'CREATE SCHEMA {schema};')
    try:
        monkeypatch.setenv('PGOPTIONS', f'-c search_path={schema}')
        sources = []
        pre_cutover = MIGRATIONS[:MIGRATIONS.index("41_operation_views.sql")]
        for filename in pre_cutover:
            source = (SQL / filename).read_text()
            if filename == '08_functions.sql':
                source = source.split('-- Режим меняет')[0]
            sources.append(source)
        run('CREATE TABLE schema_migrations(version text PRIMARY KEY);' + '\n'.join(sources) +
            '\n'.join(f"INSERT INTO schema_migrations VALUES('{f}');" for f in pre_cutover) +
            "INSERT INTO schema_migrations VALUES('08_functions.sql:start_rental_v1');" +
            (ROOT / 'tests/control.sql').read_text() + START)
        original = run('SELECT row_to_json(r) FROM rentals r ORDER BY id;', tuples=True)
        audit = run('SELECT count(*) FROM audit_log;', tuples=True)
        migrate()
        migrate()
        assert run('SELECT row_to_json(r) FROM rentals r ORDER BY id;', tuples=True) == original
        assert run('SELECT count(*) FROM audit_log;', tuples=True) == audit
        assert run('SELECT count(*) FROM schema_migrations;', tuples=True).strip() == str(len(MIGRATIONS) + len(FUNCTION_UPDATES))
        assert run(FINISH.replace('SELECT *', 'SELECT payment_status'), tuples=True).strip() == 'succeeded'
    finally:
        run(f'DROP SCHEMA {schema} CASCADE;')


def test_minute_finish_zero_distance_and_full_discount_with_services(check):
    setup = START.replace("billing_mode='km',unit_rate=4", "billing_mode='minute',unit_rate=10")
    assert check(setup + capture('finished', FINISH.replace(',70,', ',60,')) +
                 'SELECT distance_km,price FROM finished;') == '0|109.00'
    assert check(START + 'UPDATE rentals SET discount_pct=100 WHERE id=4;' +
                 capture('finished', FINISH) + 'SELECT price FROM finished;') == '100.00'


def test_close_equal_odometer_and_full_tank(check):
    assert check(ADMIN + OPEN + capture('closed', CLOSE.replace(',70,', ',60,').replace('15::', '100::')) +
                 'SELECT close_km,close_fuel,vehicle_status FROM closed;').splitlines()[-1] == '60|100|available'


def test_manual_maintenance_rejects_real_active_rental(check):
    check(START + error_sql(OPEN.replace('(1,1,', '(3,1,'), 'VEHICLE_UNAVAILABLE', 'vehicle_id'))


def test_retry_keys_are_scoped_to_rental(check):
    result = check(START + DECLINE + FINISH.replace('14::', '15::') +
                  capture('first', RETRY) +
                  'UPDATE payment_simulator_config SET decline=false;' +
                  f"SELECT * FROM retry_payment(2,4,'{K3}');" +
                  f"SELECT * FROM start_rental(2,1,1,NULL,NULL,'{K2}');" + DECLINE +
                  FINISH.replace('(2,4,70,', '(2,5,80,').replace(K1, K3) +
                  capture('second', RETRY.replace('(2,4,', '(2,5,')) +
                  'SELECT paid_rental_id,status FROM first UNION ALL SELECT paid_rental_id,status FROM second;')
    assert result.splitlines()[-2:] == ['4|failed', '5|failed']
