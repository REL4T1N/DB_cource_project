"""TB08: retry payments, original outcomes and current debt/revenue under the restricted API LOGIN."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.main import create_app
from app.schemas import RegisterRequest
from scripts.create_admin import provision_admin
from scripts.manage_db import prepare_database
from test_administration import account_data, deployment, login_headers, operator, workspace
from test_finish_api import finish, revenue, state
from test_rentals_api import db, fleet, start


def pay(ws, rental_id, *, key=None, headers=None, **kwargs):
    return ws.client.post(f'/rentals/{rental_id}/payments',
        headers={**(headers or ws.client_headers), 'Idempotency-Key': str(key or uuid4())}, **kwargs)


def debts(ws, **kwargs):
    return ws.client.get('/reports/9', headers=ws.headers, **kwargs)


def unpaid(ws, *, services=None):
    trip = start(ws, tariff_id=ws.tariffs[1], service_ids=services or []).json()
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    key = uuid4()
    response = finish(ws, trip['rental_id'], key=key, end_km=trip['start_km']+10)
    assert response.status_code == 200 and response.json()['payment_status'] == 'failed'
    return trip, response.json(), key


def test_failed_finish_debt_operator_switch_retry_and_reports_without_multiplication(fleet):
    ws = fleet
    trip, receipt, finish_key = unpaid(ws, services=ws.services)
    assert debts(ws).json() == {'report_id': 9, 'items': [
        {'id': ws.regular_id, 'full_name': ws.regular['full_name'], 'debt': receipt['price']}]}
    assert revenue(ws).json()['items'] == []
    assert start(ws, vehicle_id=ws.vehicles[1]).json()['code'] == 'OUTSTANDING_DEBT'
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    key = uuid4()
    response = pay(ws, trip['rental_id'], key=key)
    assert response.status_code == 201, response.text
    payment = response.json()
    assert payment['rental_id'] == trip['rental_id'] and payment['amount'] == receipt['price']
    assert payment['status'] == 'succeeded' and payment['debt'] == '0.00'
    assert payment['attempted_at'].endswith('+03:00')
    assert debts(ws).json() == {'report_id': 9, 'items': []}
    assert revenue(ws).json()['items'][0]['revenue'] == receipt['price']
    card = ws.client.get(f"/rentals/{trip['rental_id']}", headers=ws.client_headers).json()
    assert card['payment_attempts'] == 2 and len(card['payment_history']) == 2
    assert len(card['services']) == 2 and card['debt'] == '0.00'
    assert card['paid'] == card['price'] == receipt['price']
    assert db(ws, "SELECT count(*),count(*) FILTER(WHERE status='succeeded') FROM payments")[0] == (2, 1)
    before = state(ws)
    assert pay(ws, trip['rental_id'], key=key).json() == payment
    assert finish(ws, trip['rental_id'], key=finish_key).json() == receipt
    assert state(ws) == before
    result = pay(ws, trip['rental_id'])
    assert result.status_code == 409 and result.json() == {'code': 'ALREADY_PAID', 'field': 'rental_id'}
    assert state(ws) == before
    assert start(ws, vehicle_id=ws.vehicles[1]).status_code == 201


def test_failed_retries_replay_original_debt_after_later_success_and_first_finish_key(fleet):
    ws = fleet
    trip, receipt, finish_key = unpaid(ws)
    before = state(ws)
    initial = pay(ws, trip['rental_id'], key=finish_key)
    assert initial.status_code == 201 and initial.json()['payment_id'] == receipt['payment_id']
    assert initial.json()['status'] == 'failed' and initial.json()['debt'] == receipt['price']
    assert state(ws) == before
    key = uuid4()
    failed = pay(ws, trip['rental_id'], key=key)
    assert failed.status_code == 201 and failed.json()['status'] == 'failed'
    assert failed.json()['debt'] == receipt['price']
    assert debts(ws).json()['items'][0]['debt'] == receipt['price']
    assert revenue(ws).json()['items'] == []
    after_failure = state(ws)
    assert pay(ws, trip['rental_id'], key=key).json() == failed.json()
    assert state(ws) == after_failure
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    paid = pay(ws, trip['rental_id'])
    assert paid.status_code == 201 and paid.json()['status'] == 'succeeded'
    before = state(ws)
    assert pay(ws, trip['rental_id'], key=key).json() == failed.json()
    assert pay(ws, trip['rental_id'], key=finish_key).json() == initial.json()
    assert state(ws) == before
    assert debts(ws).json()['items'] == []
    card = ws.client.get(f"/rentals/{trip['rental_id']}", headers=ws.client_headers).json()
    assert card['payment_attempts'] == 3 and card['debt'] == '0.00'


def test_payment_key_scope_is_per_rental_and_replay_survives_next_trip(fleet):
    ws = fleet
    first, receipt, _ = unpaid(ws)
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    key = uuid4()
    original = pay(ws, first['rental_id'], key=key).json()
    second, _, _ = unpaid(ws)
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    result = pay(ws, second['rental_id'], key=key)
    assert result.status_code == 201 and result.json()['rental_id'] == second['rental_id']
    assert result.json()['payment_id'] != original['payment_id']
    before = state(ws)
    assert pay(ws, first['rental_id'], key=key).json() == original
    assert state(ws) == before
    assert debts(ws).json()['items'] == []


def test_owner_role_blocked_client_and_active_rental_errors(fleet):
    ws = fleet
    trip = start(ws).json()
    result = pay(ws, trip['rental_id'])
    assert result.status_code == 409 and result.json()['code'] == 'RENTAL_NOT_COMPLETED'
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    receipt = finish(ws, trip['rental_id']).json()
    other = account_data()
    ws.client.post('/auth/register', json=other)
    other_headers = login_headers(ws.client, other)
    before = state(ws)
    foreign = pay(ws, trip['rental_id'], headers=other_headers)
    missing = pay(ws, 2**63-1, headers=other_headers)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json() == {'code': 'NOT_FOUND', 'field': 'rental_id'}
    assert pay(ws, trip['rental_id'], headers=ws.headers).status_code == 403
    assert ws.client.post(f"/rentals/{trip['rental_id']}/payments", headers={'Idempotency-Key': str(uuid4())}).status_code == 401
    assert state(ws) == before
    db(ws, "UPDATE users SET verification_status='blocked' WHERE id=%s", (ws.regular_id,))
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    assert pay(ws, trip['rental_id']).status_code == 201
    assert debts(ws).json()['items'] == []


def test_payment_requires_uuid_valid_path_no_query_and_no_body(fleet):
    ws = fleet
    trip, _, _ = unpaid(ws)
    before = state(ws)
    path = f"/rentals/{trip['rental_id']}/payments"
    for key in (None, '', 'not-a-uuid', '1'):
        headers = dict(ws.client_headers)
        if key is not None:
            headers['Idempotency-Key'] = key
        assert ws.client.post(path, headers=headers).status_code == 422
    for identifier in ('0', '-1', 'true', '1.0', '9223372036854775808'):
        assert pay(ws, identifier).status_code == 422
    for content in ('{}', 'null', '[]', '{"actor_id":1}', 'private body'):
        result = pay(ws, trip['rental_id'], content=content)
        assert result.status_code == 422 and result.json()['code'] == 'VALIDATION_ERROR'
        assert content not in result.text
    assert pay(ws, trip['rental_id'], params={'actor_id': ws.admin_id}).status_code == 422
    assert state(ws) == before


@pytest.mark.parametrize('same_key', [True, False])
def test_concurrent_repayment_has_one_successful_payment(fleet, monkeypatch, same_key):
    ws = fleet
    trip, _, _ = unpaid(ws)
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    original = ws.client.app.state.rentals.retry_payment
    barrier = Barrier(2)
    def synchronized(*args):
        barrier.wait(timeout=10)
        return original(*args)
    monkeypatch.setattr(ws.client.app.state.rentals, 'retry_payment', synchronized)
    key = uuid4()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: pay(ws, trip['rental_id'], key=key if same_key else uuid4()), range(2)))
    assert sorted(r.status_code for r in results) == ([201, 201] if same_key else [201, 409])
    if same_key:
        assert results[0].json() == results[1].json()
    else:
        assert next(r for r in results if r.status_code == 409).json()['code'] == 'ALREADY_PAID'
    assert db(ws, "SELECT count(*),count(*) FILTER(WHERE status='succeeded') FROM payments")[0] == (2, 1)
    assert debts(ws).json()['items'] == []


@pytest.mark.parametrize('sqlstate,constraint,failures,status,code', [
    ('40001', '', 1, 201, None), ('40P01', '', 2, 201, None),
    ('40001', '', 3, 503, 'TEMPORARILY_UNAVAILABLE'), ('40P01', '', 3, 503, 'TEMPORARILY_UNAVAILABLE'),
    ('23505', 'payments_rental_id_request_key_key', 1, 201, None),
    ('23505', 'payments_rental_id_request_key_key', 3, 409, 'KEY_REUSED'),
    ('23505', 'unknown_unique', 3, 500, 'INTERNAL_ERROR'), ('23505', 'one_successful_payment', 3, 500, 'INTERNAL_ERROR'),
    ('42501', '', 3, 500, 'INTERNAL_ERROR'), ('XX000', '', 3, 500, 'INTERNAL_ERROR'),
])
def test_transaction_failure_retries_rollback_and_same_key_recovery(fleet, monkeypatch,
                                                                  sqlstate, constraint, failures, status, code):
    ws = fleet
    trip, _, _ = unpaid(ws)
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    db(ws, 'CREATE SEQUENCE retry_payment_attempts')
    db(ws, sql.SQL('''CREATE FUNCTION fail_payment_attempt() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN IF nextval({sequence}) <= {failures} THEN
            RAISE EXCEPTION USING ERRCODE={state}, CONSTRAINT={constraint}, MESSAGE='private payment failure';
        END IF; RETURN NEW; END; $$;
        CREATE TRIGGER fail_payment_attempt AFTER INSERT ON payments FOR EACH ROW EXECUTE FUNCTION fail_payment_attempt();''').format(
        sequence=sql.Literal(ws.settings.schema + '.retry_payment_attempts'), failures=sql.Literal(failures),
        state=sql.Literal(sqlstate), constraint=sql.Literal(constraint)))
    before = state(ws)
    connect = psycopg.connect
    connections = []
    def tracked_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        if kwargs.get('user') == ws.settings.user:
            connections.append(conn)
        return conn
    monkeypatch.setattr(psycopg, 'connect', tracked_connect)
    key = uuid4()
    response = pay(ws, trip['rental_id'], key=key)
    assert response.status_code == status, response.text
    attempts = min(failures+1, 3) if sqlstate in ('40001', '40P01') or constraint == 'payments_rental_id_request_key_key' else 1
    assert db(ws, 'SELECT last_value,is_called FROM retry_payment_attempts')[0] == (attempts, True)
    assert all(conn.closed for conn in connections)
    if status != 201:
        assert response.json()['code'] == code
        assert state(ws) == before
        assert len(debts(ws).json()['items']) == 1
        assert revenue(ws).json()['items'] == []
    db(ws, 'DROP TRIGGER fail_payment_attempt ON payments')
    replay = pay(ws, trip['rental_id'], key=key)
    assert replay.status_code == 201
    if status == 201:
        assert replay.json() == response.json()
    assert db(ws, 'SELECT count(*) FROM payments')[0][0] == 2
    assert debts(ws).json()['items'] == []


@pytest.mark.parametrize('params', [{'from': '2026-01-01T00:00:00Z'}, {'to': '2027-01-01T00:00:00Z'},
    {'from': '2026-01-01T00:00:00Z', 'to': '2027-01-01T00:00:00Z'}, {'min_rentals': '1'},
    {'limit': '20'}, {'offset': '0'}, {'sort': 'debt'}, {'user_id': '1'}])
def test_debt_report_rejects_period_and_other_parameters(workspace, params):
    response = debts(workspace, params=params)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'


def test_debt_report_is_admin_only(workspace):
    ws = workspace
    assert ws.client.get('/reports/9').status_code == 401
    assert ws.client.get('/reports/9', headers=ws.client_headers).status_code == 403
    assert debts(ws).json() == {'report_id': 9, 'items': []}


def test_debt_report_aggregates_control_history_and_orders_equal_debts_by_id(deployment):
    ws = SimpleNamespace(settings=deployment)
    db(ws, (Path(__file__).parent / 'control.sql').read_text(encoding='utf-8'))
    db(ws, "UPDATE payments SET status='failed'")
    db(ws, '''INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,end_time,status,start_km,end_km,distance_km,
        start_fuel,end_fuel,billing_mode,unit_rate,price,start_key,finish_key,start_payload,finish_payload)
        SELECT 2,vehicle_id,tariff_id,start_time,end_time,status,start_km,end_km,distance_km,
               start_fuel,end_fuel,billing_mode,unit_rate,1100,gen_random_uuid(),gen_random_uuid(),start_payload,finish_payload
        FROM rentals WHERE id=1''')
    admin = account_data()
    provision_admin(deployment, RegisterRequest.model_validate(admin), *operator())
    with TestClient(create_app(deployment)) as client:
        ws.client, ws.headers = client, login_headers(client, admin)
        assert debts(ws).json()['items'] == [
            {'id': 1, 'full_name': 'Первый', 'debt': '1100.00'}, {'id': 2, 'full_name': 'Второй', 'debt': '1100.00'}]
        db(ws, "UPDATE payments SET status='succeeded' WHERE rental_id=1")
        assert debts(ws).json()['items'] == [
            {'id': 2, 'full_name': 'Второй', 'debt': '1100.00'}, {'id': 1, 'full_name': 'Первый', 'debt': '800.00'}]


def test_repeated_migrations_and_debt_function_permissions(fleet):
    ws = fleet
    trip, _, _ = unpaid(ws)
    before = state(ws)
    expected = debts(ws).json()
    for _ in range(2):
        prepare_database(ws.settings.schema, ws.settings.password)
    assert state(ws) == before and debts(ws).json() == expected
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        for statement in ('UPDATE payments SET amount=0', 'UPDATE payment_simulator_config SET decline=false'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
        signature = ws.settings.schema + '.report_current_debts(bigint)'
        assert conn.execute("SELECT has_function_privilege('public',%s,'EXECUTE')", (signature,)).fetchone() == (False,)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)')
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')", (ws.regular_id,))
        conn.execute('SET search_path=pg_temp,public')
        with pytest.raises(psycopg.errors.RaiseException, match='FORBIDDEN'):
            conn.execute(sql.SQL('SELECT * FROM {}.report_current_debts(%s)').format(sql.Identifier(ws.settings.schema)), (ws.regular_id,))


def test_openapi_exposes_bodyless_payment_and_both_report_schemas(workspace):
    doc = workspace.client.get('/openapi.json').json()
    op = doc['paths']['/rentals/{id}/payments']['post']
    assert op['security'] == [{'BearerAuth': []}] and 'requestBody' not in op
    header = next(p for p in op['parameters'] if p['in'] == 'header')
    assert header['required'] and header['schema']['format'] == 'uuid'
    assert {'201', '401', '403', '404', '409', '422', '500', '503'} <= set(op['responses'])
    schemas = doc['components']['schemas']
    assert schemas['PaymentRetry']['examples'] and schemas['DebtReport']['examples']
    report = doc['paths']['/reports/{report_id}']['get']
    refs = report['responses']['200']['content']['application/json']['schema']['anyOf']
    assert {r['$ref'].split('/')[-1] for r in refs} == {'RevenueReport', 'DebtReport', 'AnalyticsReport1', 'AnalyticsReport2', 'AnalyticsReport3', 'AnalyticsReport5', 'AnalyticsReport6', 'AnalyticsReport7', 'AnalyticsReport8'}
