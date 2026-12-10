"""Phase 6: full HTTP lifecycle, deferred failures and populated-schema upgrade."""
from dataclasses import replace
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.security import Tokens
from app.maintenance import Maintenance
from app.errors import ApiError
from app.maintenance_schemas import MaintenanceQuery
from app.payments import run_retry_payment
from app.rental_finish import run_finish_rental
from app.rental_schemas import RentalQuery
from app.rental_start import run_start_rental
from app.rentals import Rentals
from app.maintenance_operations import run_open_maintenance, run_close_maintenance
from app.transactions import make_session_factory
from scripts.manage_db import OWNER, ROOT, prepare_database
from scripts.legacy_schema import FUNCTION_UPDATES, MIGRATIONS
from test_administration import deployment, workspace
from test_finish_api import finish, revenue, state
from test_maintenance_api import card, close_job, open_job
from test_payments_api import debts, pay
from test_rentals_api import db, fleet, start
from rental_setup import SETUP


def test_full_cycle_keeps_old_receipts_and_current_orm_history(fleet):
    ws = fleet
    assert ws.client.patch(f'/admin/tariffs/{ws.tariffs[1]}', headers=ws.headers,
                           json={'unit_rate': '10.00'}).status_code == 200
    start_key, finish_key, pay_key, close_key = [uuid4() for _ in range(4)]
    trip = start(ws, key=start_key, tariff_id=ws.tariffs[1]).json()
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    returned = finish(ws, trip['rental_id'], key=finish_key, end_fuel=14).json()
    assert returned['price'] == returned['debt'] == '100.00'
    assert returned['payment_status'] == 'failed' and returned['vehicle_status'] == 'maintenance'
    job = card(ws, returned['maintenance_id'])
    assert job['source_rental_id'] == trip['rental_id'] and job['fuel_level'] == 14
    assert ws.client.get('/maintenance?state=open', headers=ws.headers).json()['items'] == [job]
    assert debts(ws).json()['items'][0]['debt'] == '100.00'
    assert revenue(ws).json()['items'] == []
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    paid = pay(ws, trip['rental_id'], key=pay_key).json()
    assert paid['status'] == 'succeeded' and paid['debt'] == '0.00'
    assert close_job(ws, job['id'], end_fuel=14).json() == {'code': 'FUEL_TOO_LOW', 'field': 'end_fuel'}
    closed = close_job(ws, job['id'], key=close_key).json()
    assert closed['close_fuel'] == 15 and card(ws, job['id'])['state'] == 'closed'
    assert ws.vehicles[0] in [r['id'] for r in ws.client.get('/vehicles/available', headers=ws.client_headers).json()['items']]
    for headers in (ws.headers, ws.client_headers):
        history = ws.client.get('/rentals', headers=headers).json()
        assert history['total'] == 1 and history['items'][0]['debt'] == '0.00'
        assert history['items'][0]['payment_attempts'] == 2
        assert history['items'][0]['paid'] == '100.00'
    assert debts(ws).json()['items'] == []
    assert revenue(ws).json()['items'][0]['revenue'] == '100.00'
    next_trip = start(ws, tariff_id=ws.tariffs[1]).json()
    assert finish(ws, next_trip['rental_id'], end_km=120).status_code == 200
    open_key = uuid4()
    manual = open_job(ws, key=open_key).json()
    manual_close_key = uuid4()
    manual_closed = close_job(ws, manual['maintenance_id'], key=manual_close_key, end_km=120).json()
    assert open_job(ws).status_code == 201
    before = state(ws)
    assert start(ws, key=start_key, tariff_id=ws.tariffs[1]).json() == trip
    assert finish(ws, trip['rental_id'], key=finish_key, end_fuel=14).json() == returned
    assert pay(ws, trip['rental_id'], key=pay_key).json() == paid
    assert close_job(ws, job['id'], key=close_key).json() == closed
    assert open_job(ws, key=open_key).json() == manual
    assert close_job(ws, manual['maintenance_id'], key=manual_close_key, end_km=120).json() == manual_closed
    assert state(ws) == before
    assert revenue(ws).json()['items'][0]['revenue'] == '200.00'


def test_nested_money_stays_exact_and_aggregates_do_not_multiply(fleet):
    ws = fleet
    for service_id, price in zip(ws.services, ('999999999999.99', '0.00')):
        assert ws.client.patch(f'/admin/services/{service_id}', headers=ws.headers,
                               json={'price': price}).status_code == 200
    trip = start(ws, tariff_id=ws.tariffs[1], service_ids=ws.services).json()
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    assert finish(ws, trip['rental_id'], end_km=100).json()['price'] == '999999999999.99'
    assert pay(ws, trip['rental_id']).json()['status'] == 'failed'
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    assert pay(ws, trip['rental_id']).json()['status'] == 'succeeded'
    db(ws, "UPDATE payments SET attempted_at='2026-01-01T10:00:00+03:00'")
    item = ws.client.get(f'/rentals/{trip["rental_id"]}', headers=ws.client_headers).json()
    assert item['paid'] == item['price'] == '999999999999.99' and item['debt'] == '0.00'
    assert item['services'] == [dict(id=i, name=f'Service {position}', price=p)
        for position, (i, p) in enumerate(zip(ws.services, ('999999999999.99', '0.00')))]
    assert item['payment_attempts'] == 3
    assert [p['amount'] for p in item['payment_history']] == ['999999999999.99'] * 3
    assert [p['id'] for p in item['payment_history']] == sorted(p['id'] for p in item['payment_history'])
    assert not {'start_key', 'finish_key', 'start_payload', 'finish_payload', 'password_hash'} & item.keys()
    page = ws.client.get('/rentals?limit=1', headers=ws.client_headers).json()
    assert page['items'] == [item] and page['total'] == 1
    assert ws.client.get('/rentals?offset=1', headers=ws.client_headers).json() == {
        'items': [], 'limit': 20, 'offset': 1, 'total': 1}


def deferred_failure(ws, table, *, state='XX000', failures=3):
    db(ws, 'CREATE SEQUENCE deferred_attempts')
    db(ws, sql.SQL("""CREATE FUNCTION fail_cycle_commit() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
        IF nextval({sequence}) <= {failures} THEN
            RAISE EXCEPTION USING ERRCODE={state},MESSAGE='private deferred cycle failure';
        END IF; RETURN NEW; END $$;
        CREATE CONSTRAINT TRIGGER fail_cycle_commit AFTER INSERT ON {table}
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_cycle_commit();""").format(
        sequence=sql.Literal(ws.settings.schema + '.deferred_attempts'), failures=sql.Literal(failures),
        state=sql.Literal(state), table=sql.Identifier(table)))


@pytest.mark.parametrize('command', ['start', 'finish', 'pay', 'open', 'close'])
def test_commit_failure_cancels_all_changes_and_same_key_can_retry(fleet, command):
    ws = fleet
    key = uuid4()
    if command in {'finish', 'pay'}:
        trip = start(ws, tariff_id=ws.tariffs[1]).json()
        if command == 'pay':
            db(ws, 'UPDATE payment_simulator_config SET decline=true')
            assert finish(ws, trip['rental_id'], end_fuel=14).status_code == 200
            db(ws, 'UPDATE payment_simulator_config SET decline=false')
    if command == 'close':
        job = open_job(ws).json()
    actions = {
        'start': lambda: start(ws, key=key),
        'finish': lambda: finish(ws, trip['rental_id'], key=key, end_fuel=14),
        'pay': lambda: pay(ws, trip['rental_id'], key=key),
        'open': lambda: open_job(ws, key=key),
        'close': lambda: close_job(ws, job['maintenance_id'], key=key),
    }
    table = 'payments' if command in {'finish', 'pay'} else 'audit_log'
    deferred_failure(ws, table)
    before = state(ws)
    result = actions[command]()
    assert result.status_code == 500 and result.json() == {'code': 'INTERNAL_ERROR'}
    assert state(ws) == before
    assert ws.client.get('/rentals', headers=ws.client_headers).status_code == 200
    assert ws.client.get('/maintenance', headers=ws.headers).status_code == 200
    db(ws, sql.SQL('DROP TRIGGER fail_cycle_commit ON {}').format(sql.Identifier(table)))
    result = actions[command]()
    assert result.status_code == (201 if command in {'start', 'open', 'pay'} else 200), result.text
    after = state(ws)
    assert actions[command]().json() == result.json()
    assert state(ws) == after


@pytest.mark.parametrize('command', ['start', 'finish'])
@pytest.mark.parametrize('sqlstate,failures,status', [('40001', 1, 200), ('40P01', 2, 200), ('40001', 3, 503)])
def test_aborted_commit_retries_the_whole_transaction(fleet, command, sqlstate, failures, status):
    ws = fleet
    key = uuid4()
    if command == 'finish':
        trip = start(ws, tariff_id=ws.tariffs[1]).json()
    action = (lambda: start(ws, key=key)) if command == 'start' else (
        lambda: finish(ws, trip['rental_id'], key=key, end_fuel=14))
    table = 'audit_log' if command == 'start' else 'payments'
    deferred_failure(ws, table, state=sqlstate, failures=failures)
    before = state(ws)
    response = action()
    assert response.status_code == (201 if command == 'start' and status == 200 else status), response.text
    if status == 503:
        assert response.json() == {'code': 'TEMPORARILY_UNAVAILABLE'}
        assert state(ws) == before
        assert db(ws, 'SELECT last_value FROM deferred_attempts') == [(3,)]
    db(ws, sql.SQL('DROP TRIGGER fail_cycle_commit ON {}').format(sql.Identifier(table)))
    result = action()
    assert result.status_code == (201 if command == 'start' else 200)
    if status == 200:
        assert result.json() == response.json()
    assert db(ws, 'SELECT count(*) FROM rentals') == [(1,)]
    assert db(ws, 'SELECT count(*) FROM payments') == [(1 if command == 'finish' else 0,)]


@pytest.mark.parametrize('method', ['list', 'card'])
def test_maintenance_services_check_database_role(workspace, method):
    ws = workspace
    service = ws.client.app.state.maintenance
    with pytest.raises(ApiError) as error:
        if method == 'list':
            service.list(ws.regular_id, MaintenanceQuery())
        else:
            service.card(ws.regular_id, 2**63 - 1)
    assert (error.value.status_code, error.value.code) == (403, 'FORBIDDEN')


@pytest.mark.parametrize('previous_acl', ['52_backend_roles.sql', '54_backend_roles.sql'])
def test_upgrade_preserves_sql_receipts_keys_and_history(deployment, previous_acl):
    name = 'cycle_upgrade_' + uuid4().hex
    schema = sql.Identifier(name)
    settings = replace(deployment, schema=name)
    factory = make_session_factory(settings)
    start_key, finish_key, pay_key, auto_close_key, open_key, close_key = [uuid4() for _ in range(6)]
    try:
        with psycopg.connect(autocommit=True) as conn:
            with conn.transaction():
                conn.execute(sql.SQL('CREATE SCHEMA {} AUTHORIZATION {}; SET LOCAL ROLE {}; '
                                     'SET LOCAL search_path={}').format(
                    schema, sql.Identifier(OWNER), sql.Identifier(OWNER), schema))
                conn.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY, '
                             'applied_at timestamptz NOT NULL DEFAULT current_timestamp)')
                for filename in MIGRATIONS:
                    boundary = ('53_operation_reads_orm.sql' if previous_acl == '52_backend_roles.sql'
                                else '55_retire_legacy_functions.sql')
                    if filename == boundary:
                        break
                    conn.execute((ROOT / 'sql' / filename).read_text(encoding='utf-8'))
                    conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (filename,))
                for version, _ in FUNCTION_UPDATES:
                    conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (version,))
                conn.execute((ROOT / 'tests/control.sql').read_text(encoding='utf-8'))
                conn.execute(SETUP)
                conn.execute("UPDATE users SET role='admin',verification_status=NULL WHERE id=1; "
                             "UPDATE tariffs SET billing_mode='km'; UPDATE payment_simulator_config SET decline=true")
                with conn.cursor(row_factory=dict_row) as cursor:
                    started = cursor.execute('SELECT * FROM start_rental(2,1,1,ARRAY[]::bigint[],NULL,%s)',
                                             (start_key,)).fetchone()
                    trip_id = started['rental_id']
                    returned = cursor.execute('SELECT * FROM finish_rental(2,%s,70,14::smallint,%s)',
                                              (trip_id, finish_key)).fetchone()
                    cursor.execute('UPDATE payment_simulator_config SET decline=false')
                    paid = cursor.execute('SELECT * FROM retry_payment(2,%s,%s)', (trip_id, pay_key)).fetchone()
                    auto_closed = cursor.execute('SELECT * FROM close_maintenance(1,%s,70,15::smallint,%s)',
                        (returned['maintenance_id'], auto_close_key)).fetchone()
                    opened = cursor.execute("SELECT * FROM open_maintenance(1,1,'inspection',%s)", (open_key,)).fetchone()
                    closed = cursor.execute('SELECT * FROM close_maintenance(1,%s,80,15::smallint,%s)',
                        (opened['maintenance_id'], close_key)).fetchone()
                    cursor.execute('SELECT * FROM start_rental(2,1,1,ARRAY[]::bigint[],NULL,%s)', (uuid4(),))
                conn.execute((ROOT / 'sql' / previous_acl).read_text(encoding='utf-8'))
                conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (previous_acl,))
            with psycopg.connect(**settings.connection_kwargs()) as old_backend:
                if previous_acl == '52_backend_roles.sql':
                    assert old_backend.execute(sql.SQL('SELECT total FROM {}.list_maintenance(1,NULL,NULL,NULL,20,0,\'id\')')
                        .format(schema)).fetchone()[0] == 2
                else:
                    assert old_backend.execute(sql.SQL('SELECT count(*) FROM {}.maintenance')
                        .format(schema)).fetchone()[0] == 2

            def snapshot():
                return {table: conn.execute(sql.SQL('SELECT jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {}.{} t')
                    .format(schema, sql.Identifier(table))).fetchone()[0]
                    for table in ('users', 'driving_licenses', 'license_categories', 'brands', 'models',
                                  'tariffs', 'services', 'promocodes', 'vehicles', 'rentals',
                                  'rental_services', 'user_promocodes', 'payments', 'maintenance', 'audit_log')}

            before = snapshot()
            for _ in range(3):
                prepare_database(name, settings.password)
                assert snapshot() == before
            assert run_start_rental(factory, 2, 1, 1, [], None, start_key) == started
            assert run_finish_rental(factory, 2, trip_id, 70, 14, finish_key) == returned
            assert run_retry_payment(factory, 2, trip_id, pay_key) == paid
            assert run_close_maintenance(factory, 1, returned['maintenance_id'], 70, 15, auto_close_key) == auto_closed
            assert run_open_maintenance(factory, 1, 1, 'inspection', open_key) == opened
            assert run_close_maintenance(factory, 1, opened['maintenance_id'], 80, 15, close_key) == closed
            assert snapshot() == before
            # HTTP replays under the real restricted LOGIN preserve old SQL receipts.
            tokens = Tokens(settings)
            client_headers = {'Authorization': 'Bearer ' + tokens.issue(2)}
            admin_headers = {'Authorization': 'Bearer ' + tokens.issue(1)}
            commands = [
                ('/rentals', client_headers, start_key,
                 {'vehicle_id': 1, 'tariff_id': 1, 'service_ids': []}, 201, 'rental_id', trip_id),
                (f'/rentals/{trip_id}/finish', client_headers, finish_key,
                 {'end_km': 70, 'end_fuel': 14}, 200, 'rental_id', trip_id),
                (f'/rentals/{trip_id}/payments', client_headers, pay_key,
                 None, 201, 'payment_id', paid['payment_id']),
                ('/maintenance', admin_headers, open_key,
                 {'vehicle_id': 1, 'reason': 'inspection'}, 201, 'maintenance_id', opened['maintenance_id']),
                (f"/maintenance/{opened['maintenance_id']}/close", admin_headers, close_key,
                 {'end_km': 80, 'end_fuel': 15}, 200, 'maintenance_id', opened['maintenance_id']),
            ]
            with TestClient(create_app(settings)) as client:
                assert client.get('/health').status_code == 200
                for path, headers, key, payload, status, field, value in commands:
                    response = client.post(path, headers={**headers, 'Idempotency-Key': str(key)},
                                           **({'json': payload} if payload is not None else {}))
                    assert response.status_code == status, response.text
                    assert response.json()[field] == value
                for number in range(1, 10):
                    params = {} if number in (1, 3, 9) else {
                        'from': '2025-01-01T00:00:00+03:00', 'to': '2100-01-01T00:00:00+03:00'}
                    response = client.get(f'/reports/{number}', headers=admin_headers, params=params)
                    assert response.status_code == 200 and response.json()['report_id'] == number
            assert snapshot() == before
            rentals, maintenance = Rentals(settings, factory), Maintenance(settings, factory)
            assert rentals.history({'id': 2, 'role': 'client'}, RentalQuery())['total'] == 2
            assert rentals.card({'id': 2, 'role': 'client'}, trip_id)['debt'] == 0
            assert maintenance.list(1, MaintenanceQuery())['total'] == 2
            assert maintenance.card(1, opened['maintenance_id'])['state'] == 'closed'
            with psycopg.connect(**settings.connection_kwargs(), autocommit=True) as backend:
                for view in ('v_rental_cards', 'v_rental_details', 'v_available_vehicle_catalog', 'v_maintenance_details'):
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        backend.execute(sql.SQL('SELECT * FROM {}.{}').format(schema, sql.Identifier(view)))
                assert backend.execute("SELECT count(*),bool_or(has_function_privilege(current_user,p.oid,'EXECUTE')) "
                    "FROM pg_proc p WHERE pronamespace=%s::regnamespace AND proname IN "
                    "('list_maintenance','get_maintenance_card')", (name,)).fetchone() == (0, None)
    finally:
        factory.kw['bind'].dispose()
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(schema))
