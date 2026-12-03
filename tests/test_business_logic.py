from decimal import Decimal
from uuid import uuid4

import pytest
from db import SQL, run
from conftest import ROOT
from migrate import FUNCTION_UPDATES, MIGRATIONS, migrate


@pytest.mark.parametrize('seconds,km,mode,rate,discount,services,expected', [
    (601, 7, 'minute', 10, 10, 80, '179.00'),
    (601, 7, 'km', 4, 10, 80, '105.20'),
    (0, 0, 'minute', 10, 0, 0, '10.00'),
    (0, 0, 'km', 4, 0, 0, '0.00'),
    (60, 1, 'minute', 10, 0, 0, '10.00'),
    ('60.0001', 1, 'minute', 10, 0, 0, '20.00'),
    (61, 2, 'km', 4, 0, 0, '8.00'),
    (61, 2, 'minute', 10, 100, 80, '80.00'),
    (3600, 0, 'km', 4, 0, 80, '80.00'),
    # Rounding the base or services first would produce a different total.
    (1, 1, 'km', '0.015', 50, '0.004', '0.01'),
    (1, 1, 'km', '0.005', 0, 0, '0.01'),
    (1, 2147483647, 'km', 1, 0, 0, '2147483647.00'),
])
def test_price(check, seconds, km, mode, rate, discount, services, expected):
    assert Decimal(check(f"SELECT calculate_price({seconds},{km},'{mode}',{rate},{discount},{services});",
                         controls=False)) == Decimal(expected)


BAD_ARGUMENTS = [
    (0, 'NULL'), (0, '-1'), (0, "'NaN'"), (0, "'Infinity'"), (0, "'-Infinity'"),
    (1, 'NULL'), (1, '-1'), (2, 'NULL'), (2, "'day'"),
    (3, 'NULL'), (3, '0'), (3, '-1'), (3, "'NaN'"), (3, "'Infinity'"), (3, "'-Infinity'"),
    (4, 'NULL'), (4, '-0.01'), (4, '100.01'), (4, "'NaN'"), (4, "'Infinity'"), (4, "'-Infinity'"),
    (5, 'NULL'), (5, '-1'), (5, "'NaN'"), (5, "'Infinity'"), (5, "'-Infinity'"),
]


@pytest.mark.parametrize('index,value', BAD_ARGUMENTS)
def test_price_rejects_bad_arguments(check, index, value):
    args = ['60', '0', "'minute'", '10', '0', '0']
    args[index] = value
    field = ['elapsed_seconds', 'distance_km', 'billing_mode', 'unit_rate', 'discount_pct', 'services_total'][index]
    with pytest.raises(RuntimeError, match=field):
        check('SELECT calculate_price(' + ','.join(args) + ');', controls=False)


@pytest.mark.parametrize('change', ['kilometrage=59', 'kilometrage=-1'])
def test_odometer_cannot_decrease(check, change):
    with pytest.raises(RuntimeError, match='odometer cannot decrease'):
        check(f'UPDATE vehicles SET {change} WHERE id=1;')


def test_odometer_can_stay_or_increase(check):
    assert check('UPDATE vehicles SET kilometrage=60; UPDATE vehicles SET kilometrage=61; '
                 'SELECT kilometrage FROM vehicles;') == '61'


@pytest.mark.parametrize('statement', [
    'UPDATE rentals SET price=0 WHERE id=1',
    "UPDATE rentals SET status='active' WHERE id=1",
    'UPDATE rentals SET price=price WHERE id=1',
    'UPDATE rentals SET end_time=start_time-interval \'1 second\' WHERE id=1',
    'UPDATE rentals SET end_km=NULL WHERE id=1',
    'DELETE FROM rentals WHERE id=1',
])
def test_completed_is_immutable(check, statement):
    with pytest.raises(RuntimeError, match='completed rental is immutable'):
        check(statement + ';')


ACTIVE = """INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,status,start_km,start_fuel,
    billing_mode,unit_rate,start_key,start_payload)
    VALUES(1,1,1,'2025-03-01','active',60,50,'minute',10,gen_random_uuid(),
           '{"password":"secret", "driving_license_id":"1234567890"}');"""
FINISH = """UPDATE rentals SET status='completed',end_time=start_time,end_km=start_km,
    distance_km=0,end_fuel=50,price=10,finish_key=gen_random_uuid(),
    finish_payload='{"password_hash":"hidden"}' WHERE status='active';"""


def test_active_can_finish_and_audits_are_redacted(check):
    result = check("SELECT set_config('app.actor_id','2',true) IS NOT NULL;" + ACTIVE + FINISH + """
        SELECT action,actor_id,old_row->>'status',new_row->>'status',
               new_row ? 'start_payload',new_row ? 'finish_payload',changed_at IS NOT NULL
        FROM audit_log WHERE entity='rentals' AND entity_id=4 ORDER BY id;
    """)
    assert result.splitlines() == ['t', 'INSERT|2||active|f|f|t', 'UPDATE|2|active|completed|f|f|t']


def test_active_completion_still_obeys_check(check):
    with pytest.raises(RuntimeError, match='violates check constraint'):
        check(ACTIVE + FINISH.replace('end_km=start_km', 'end_km=start_km-1'))


def test_audit_delete_and_vehicle_snapshots(check):
    assert check(ACTIVE + "DELETE FROM rentals WHERE status='active';" + """
        UPDATE vehicles SET kilometrage=61 WHERE id=1;
        SELECT entity,action,actor_id,old_row->>'kilometrage',new_row->>'kilometrage',
               old_row IS NULL,new_row IS NULL FROM audit_log
        WHERE (entity='rentals' AND entity_id=4 AND action='DELETE')
           OR (entity='vehicles' AND action='UPDATE') ORDER BY id;
    """).splitlines() == ['rentals|DELETE||||f|t', 'vehicles|UPDATE||60|61|f|f']


@pytest.mark.parametrize('actor', ['abc', '-1', '0', '9223372036854775808'])
def test_invalid_actor_rejects_write(check, actor):
    with pytest.raises(RuntimeError, match='app.actor_id must be a positive bigint'):
        check(f"SET LOCAL app.actor_id='{actor}'; UPDATE vehicles SET kilometrage=61;")


def test_failed_writes_do_not_leave_audit(check):
    assert check("""
        DO $$ BEGIN
            BEGIN
                UPDATE vehicles SET kilometrage=59;
            EXCEPTION WHEN check_violation THEN NULL;
            END;
            BEGIN
                UPDATE rentals SET price=0 WHERE id=1;
            EXCEPTION WHEN check_violation THEN NULL;
            END;
            BEGIN
                UPDATE vehicles SET kilometrage=61;
                RAISE EXCEPTION 'rollback successful audited write';
            EXCEPTION WHEN raise_exception THEN NULL;
            END;
        END $$;
        SELECT count(*) FROM audit_log WHERE action <> 'INSERT';
    """) == '0'


def test_upgrade_repeat_migration_and_actor_scope(monkeypatch):
    schema = 'business_test_' + uuid4().hex
    run(f'CREATE SCHEMA {schema};')
    try:
        monkeypatch.setenv('PGOPTIONS', f'-c search_path={schema}')
        # Reproduce an already populated deployment at version 07.
        run('BEGIN; CREATE TABLE schema_migrations(version text PRIMARY KEY, '
            'applied_at timestamptz NOT NULL DEFAULT current_timestamp);' +
            '\n'.join((SQL / f).read_text() +
                      f"\nINSERT INTO schema_migrations(version) VALUES ('{f}');"
                      for f in MIGRATIONS[:4]) +
            (ROOT / 'tests/control.sql').read_text() + 'COMMIT;')
        history_sql = "SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM rentals r;"
        original_history = run(history_sql, tuples=True)
        migrate()
        migrate()
        assert run(history_sql, tuples=True) == original_history
        assert run('SELECT count(*) FROM schema_migrations;', tuples=True).strip() == str(len(MIGRATIONS) + len(FUNCTION_UPDATES))
        assert run('SELECT count(*) FROM audit_log;', tuples=True).strip() == '0'
        assert run('SELECT count(*) FROM rentals;', tuples=True).strip() == '3'
        assert run("BEGIN; SET LOCAL app.actor_id='2'; UPDATE vehicles SET kilometrage=61; COMMIT;"
                   "BEGIN; UPDATE vehicles SET kilometrage=62; COMMIT;"
                   "SELECT coalesce(actor_id::text,'NULL') FROM audit_log ORDER BY id;",
                   tuples=True).splitlines() == ['2', 'NULL']
    finally:
        run(f'DROP SCHEMA {schema} CASCADE;')


def test_vehicle_insert_delete_audit(check):
    assert check("""
        INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,
                             fuel_level,kilometrage,status,commissioned_at)
        VALUES(1,'AUDIT','ABCDEFGH987654321',2020,'petrol',50,0,'available',now());
        DELETE FROM vehicles WHERE id=2;
        SELECT action,entity_id,old_row IS NULL,new_row IS NULL,
               coalesce(new_row,old_row)->>'kilometrage',actor_id IS NULL
        FROM audit_log WHERE entity='vehicles' AND entity_id=2 ORDER BY id;
    """).splitlines() == ['INSERT|2|t|f|0|t', 'DELETE|2|f|t|0|t']


def test_empty_actor_is_service_operation(check):
    assert check("SET LOCAL app.actor_id=''; UPDATE vehicles SET kilometrage=61; "
                 "SELECT actor_id IS NULL FROM audit_log WHERE action='UPDATE';") == 't'
