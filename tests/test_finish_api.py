"""TB06: committed receipts, payment outcomes, retries and current revenue on PostgreSQL 16."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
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
from test_rentals_api import db, fleet, start


PERIOD = {'from': '2000-01-01T00:00:00+03:00', 'to': '2100-01-01T00:00:00+03:00'}


def finish(ws, rental_id, *, key=None, headers=None, **changes):
    return ws.client.post(f'/rentals/{rental_id}/finish',
                          headers={**(headers or ws.client_headers), 'Idempotency-Key': str(key or uuid4())},
                          json={'end_km': 110, 'end_fuel': 15, **changes})


def revenue(ws, params=None, headers=None, report_id=4):
    return ws.client.get(f'/reports/{report_id}', params=PERIOD if params is None else params,
                         headers=ws.headers if headers is None else headers)


def state(ws):
    return db(ws, '''SELECT
        (SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM rentals r),
        (SELECT jsonb_agg(to_jsonb(v) ORDER BY id) FROM vehicles v),
        (SELECT jsonb_agg(to_jsonb(p) ORDER BY id) FROM payments p),
        (SELECT jsonb_agg(to_jsonb(m) ORDER BY id) FROM maintenance m),
        (SELECT jsonb_agg(to_jsonb(a) ORDER BY id) FROM audit_log a),
        (SELECT jsonb_agg(to_jsonb(s) ORDER BY rental_id,service_id) FROM rental_services s)''')


@pytest.mark.parametrize('decline', [False, True])
@pytest.mark.parametrize('fuel', [14, 15])
def test_return_receipt_catalog_history_and_current_revenue(fleet, decline, fuel):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1], service_ids=[ws.services[1]]).json()
    assert revenue(ws).json() == {'report_id': 4, 'items': []}
    db(ws, 'UPDATE payment_simulator_config SET decline=%s', (decline,))
    response = finish(ws, trip['rental_id'], end_fuel=fuel)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt['rental_id'] == trip['rental_id'] and receipt['status'] == 'completed'
    assert receipt['end_km'] == 110 and receipt['end_fuel'] == fuel and receipt['distance_km'] == 10
    assert receipt['price'] == '149.90'
    assert receipt['payment_status'] == ('failed' if decline else 'succeeded')
    assert receipt['debt'] == ('149.90' if decline else '0.00')
    assert receipt['end_time'].endswith('+03:00')
    assert receipt['vehicle_status'] == ('maintenance' if fuel < 15 else 'available')
    assert (receipt['maintenance_id'] is not None) == (fuel < 15)
    assert db(ws, 'SELECT count(*) FROM payments')[0][0] == 1
    assert db(ws, 'SELECT count(*) FROM maintenance')[0][0] == (1 if fuel < 15 else 0)
    assert db(ws, 'SELECT kilometrage,fuel_level,status FROM vehicles WHERE id=%s', (ws.vehicles[0],))[0] == (
        110, fuel, receipt['vehicle_status'])
    catalog = ws.client.get('/vehicles/available', headers=ws.client_headers).json()
    assert (ws.vehicles[0] in [v['id'] for v in catalog['items']]) == (fuel >= 15)
    card = ws.client.get(f"/rentals/{trip['rental_id']}", headers=ws.client_headers).json()
    assert card['status'] == 'completed' and card['price'] == receipt['price']
    assert card['payment_attempts'] == 1 and card['debt'] == receipt['debt']
    assert card['payment_history'][0]['id'] == receipt['payment_id']
    assert ws.client.get('/rentals?status=completed', headers=ws.client_headers).json()['items'] == [card]
    items = revenue(ws).json()['items']
    if decline:
        assert items == []
    else:
        assert items == [{'month': receipt['end_time'][:7] + '-01', 'revenue': '149.90'}]
    # The materialized view is deliberately stale: the HTTP report reads current payments.
    assert db(ws, 'SELECT count(*) FROM mv_monthly_revenue')[0][0] == 0


def test_receipt_uses_start_snapshots_of_tariff_services_and_promo(fleet):
    ws = fleet
    promo = db(ws, """INSERT INTO promocodes(code,percent,valid_from,valid_until)
        VALUES ('SNAPSHOT',20,clock_timestamp()-interval '1 day',clock_timestamp()+interval '1 day') RETURNING id""")[0][0]
    db(ws, 'INSERT INTO user_promocodes(user_id,promocode_id,assigned_at) VALUES (%s,%s,clock_timestamp())', (ws.regular_id, promo))
    trip = start(ws, tariff_id=ws.tariffs[1], service_ids=ws.services, promo_code='snapshot').json()
    db(ws, 'UPDATE tariffs SET unit_rate=100,enabled=false WHERE id=%s', (ws.tariffs[1],))
    db(ws, 'UPDATE services SET price=1,enabled=false')
    db(ws, 'UPDATE promocodes SET percent=100,enabled=false WHERE id=%s', (promo,))
    receipt = finish(ws, trip['rental_id']).json()
    assert receipt['price'] == '123456789142.26'  # 10 * 9.99 * 80% + both original service prices.
    assert revenue(ws).json()['items'][0]['revenue'] == receipt['price']
    card = ws.client.get(f"/rentals/{trip['rental_id']}", headers=ws.client_headers).json()
    assert card['unit_rate'] == '9.99' and Decimal(card['discount_pct']) == 20
    assert [s['price'] for s in card['services']] == ['123456789012.34', '50.00']


@pytest.mark.parametrize('seconds,expected', [(1, '9.99'), (61, '19.98')])
def test_minute_receipt_rounds_up_with_one_minute_minimum(fleet, seconds, expected):
    ws = fleet
    trip = start(ws).json()
    db(ws, "UPDATE rentals SET start_time=clock_timestamp()-make_interval(secs=>%s) WHERE id=%s", (seconds, trip['rental_id']))
    assert finish(ws, trip['rental_id'], end_km=100).json()['price'] == expected


def test_zero_km_receipt_can_succeed_when_simulator_declines(fleet):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1]).json()
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    response = finish(ws, trip['rental_id'], end_km=100)
    assert response.status_code == 200
    assert response.json()['price'] == '0.00' and response.json()['payment_status'] == 'succeeded'
    assert response.json()['debt'] == '0.00'


def test_repeat_after_next_trip_returns_original_receipt_and_key_conflicts(fleet):
    ws = fleet
    first = start(ws, tariff_id=ws.tariffs[1]).json()
    key = uuid4()
    original = finish(ws, first['rental_id'], key=key)
    assert original.status_code == 200
    after_finish = state(ws)
    assert finish(ws, first['rental_id'], key=key).json() == original.json()
    assert state(ws) == after_finish
    changed = finish(ws, first['rental_id'], key=key, end_km=111)
    assert changed.status_code == 409 and changed.json()['code'] == 'KEY_REUSED'
    assert finish(ws, first['rental_id']).json()['code'] == 'ALREADY_CLOSED'
    second = start(ws, tariff_id=ws.tariffs[1]).json()
    assert second['rental_id'] != first['rental_id']
    active = state(ws)
    assert finish(ws, second['rental_id'], key=key, end_km=120).json()['code'] == 'KEY_REUSED'
    assert finish(ws, first['rental_id'], key=key).json() == original.json()
    assert state(ws) == active
    assert finish(ws, second['rental_id'], end_km=120).status_code == 200
    after_second = state(ws)
    assert finish(ws, first['rental_id'], key=key).json() == original.json()
    assert state(ws) == after_second
    assert db(ws, 'SELECT count(*) FROM payments')[0][0] == 2


def test_repeat_after_maintenance_and_later_payment_keeps_original_outcome(fleet):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1]).json()
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    key = uuid4()
    receipt = finish(ws, trip['rental_id'], key=key, end_fuel=14).json()
    assert ws.client.post(f"/maintenance/{receipt['maintenance_id']}/close",
        headers={**ws.headers, 'Idempotency-Key': str(uuid4())},
        json={'end_km': 110, 'end_fuel': 15}).status_code == 200
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    assert ws.client.post(f"/rentals/{trip['rental_id']}/payments",
        headers={**ws.client_headers, 'Idempotency-Key': str(uuid4())}).status_code == 201
    before = state(ws)
    assert finish(ws, trip['rental_id'], key=key, end_fuel=14).json() == receipt
    assert state(ws) == before
    assert receipt['payment_status'] == 'failed' and receipt['debt'] == '99.90'
    assert receipt['vehicle_status'] == 'maintenance'
    card = ws.client.get(f"/rentals/{trip['rental_id']}", headers=ws.client_headers).json()
    assert card['debt'] == '0.00' and card['payment_attempts'] == 2
    assert revenue(ws).json()['items'][0]['revenue'] == '99.90'


def test_owner_role_and_blocked_driver_return(fleet):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1]).json()
    other = account_data()
    ws.client.post('/auth/register', json=other)
    other_headers = login_headers(ws.client, other)
    before = state(ws)
    foreign = finish(ws, trip['rental_id'], headers=other_headers)
    missing = finish(ws, 2**63-1, headers=other_headers)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json() == {'code': 'NOT_FOUND', 'field': 'rental_id'}
    assert finish(ws, trip['rental_id'], headers=ws.headers).status_code == 403
    assert ws.client.post(f"/rentals/{trip['rental_id']}/finish", json={'end_km': 110, 'end_fuel': 15},
                          headers={'Idempotency-Key': str(uuid4())}).status_code == 401
    assert state(ws) == before
    db(ws, "UPDATE users SET verification_status='blocked' WHERE id=%s", (ws.regular_id,))
    assert finish(ws, trip['rental_id']).status_code == 200


@pytest.mark.parametrize('changes', [
    {'end_km': True}, {'end_km': 100.0}, {'end_km': '110'}, {'end_km': -1}, {'end_km': 2**31},
    {'end_km': None}, {'end_fuel': False}, {'end_fuel': 15.0}, {'end_fuel': '15'},
    {'end_fuel': -1}, {'end_fuel': 101}, {'end_fuel': None}, {'actor_id': 1}, {'price': '1.00'},
    {'vehicle_id': 1}, {'payment_status': 'succeeded'},
])
def test_finish_input_validation_is_strict_without_writes(fleet, changes):
    trip = start(fleet).json()
    before = state(fleet)
    response = finish(fleet, trip['rental_id'], **changes)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'
    assert state(fleet) == before


def test_finish_validates_uuid_required_fields_path_and_odometer(fleet):
    ws = fleet
    trip = start(ws).json()
    before = state(ws)
    for key in (None, '', 'not-a-uuid'):
        headers = dict(ws.client_headers)
        if key is not None:
            headers['Idempotency-Key'] = key
        assert ws.client.post(f"/rentals/{trip['rental_id']}/finish", json={'end_km': 110, 'end_fuel': 15}, headers=headers).status_code == 422
    for body in ({}, {'end_km': 110}, {'end_fuel': 15}):
        assert ws.client.post(f"/rentals/{trip['rental_id']}/finish", json=body,
                              headers={**ws.client_headers, 'Idempotency-Key': str(uuid4())}).status_code == 422
    for identifier in ('0', '-1', 'true', '1.0', '9223372036854775808'):
        assert finish(ws, identifier).status_code == 422
    response = finish(ws, trip['rental_id'], end_km=99)
    assert response.status_code == 422 and response.json() == {'code': 'INVALID_ODOMETER', 'field': 'end_km'}
    assert state(ws) == before


@pytest.mark.parametrize('point', ['vehicle', 'maintenance'])
def test_technical_failure_after_payment_rolls_back_everything_and_same_key_succeeds(fleet, point):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1], service_ids=[ws.services[1]]).json()
    before = state(ws)
    db(ws, '''CREATE FUNCTION fail_finish() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS(SELECT FROM payments WHERE rental_id=(SELECT id FROM rentals WHERE status='completed')) THEN
                RAISE EXCEPTION 'test did not reach payment';
            END IF;
            RAISE EXCEPTION USING ERRCODE='XX000', MESSAGE='private failure after INSERT payment';
        END; $$;''')
    table = 'vehicles' if point == 'vehicle' else 'maintenance'
    db(ws, f'CREATE TRIGGER fail_finish {"BEFORE UPDATE" if point == "vehicle" else "AFTER INSERT"} ON {table} FOR EACH ROW EXECUTE FUNCTION fail_finish()')
    key = uuid4()
    response = finish(ws, trip['rental_id'], key=key, end_fuel=14)
    assert response.status_code == 500 and response.json() == {'code': 'INTERNAL_ERROR'}
    assert state(ws) == before
    assert revenue(ws).json()['items'] == []
    db(ws, f'DROP TRIGGER fail_finish ON {table}')
    response = finish(ws, trip['rental_id'], key=key, end_fuel=14)
    assert response.status_code == 200 and response.json()['maintenance_id'] is not None
    assert db(ws, 'SELECT count(*) FROM payments')[0][0] == 1
    assert db(ws, 'SELECT count(*) FROM maintenance')[0][0] == 1
    assert db(ws, 'SELECT finish_key FROM rentals')[0][0] == key


@pytest.mark.parametrize('same_key', [True, False])
def test_concurrent_finishes_create_one_payment(fleet, monkeypatch, same_key):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1]).json()
    barrier = Barrier(2)
    original = ws.client.app.state.rentals.finish

    def synchronized(*args):
        barrier.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(ws.client.app.state.rentals, 'finish', synchronized)
    key = uuid4()
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: finish(ws, trip['rental_id'], key=key if same_key else uuid4()), range(2)))
    assert sorted(r.status_code for r in responses) == ([200, 200] if same_key else [200, 409])
    if same_key:
        assert responses[0].json() == responses[1].json()
    else:
        assert next(r for r in responses if r.status_code == 409).json()['code'] == 'ALREADY_CLOSED'
    assert db(ws, 'SELECT count(*) FROM payments')[0][0] == 1


@pytest.mark.parametrize('sqlstate,constraint,failures,status,code', [
    ('40001', '', 1, 200, None), ('40P01', '', 2, 200, None),
    ('40001', '', 3, 503, 'TEMPORARILY_UNAVAILABLE'), ('40P01', '', 3, 503, 'TEMPORARILY_UNAVAILABLE'),
    ('23505', 'rentals_user_id_finish_key_key', 1, 200, None),
    ('23505', 'payments_rental_id_request_key_key', 1, 200, None),
    ('23505', 'rentals_user_id_finish_key_key', 3, 409, 'KEY_REUSED'),
    ('23505', 'payments_rental_id_request_key_key', 3, 409, 'KEY_REUSED'),
    ('23505', 'unknown_unique', 3, 500, 'INTERNAL_ERROR'), ('42501', '', 3, 500, 'INTERNAL_ERROR'),
])
def test_finish_replays_complete_transactions_with_same_key_and_closes_connections(fleet, monkeypatch,
                                                                                 sqlstate, constraint, failures, status, code):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1]).json()
    db(ws, 'CREATE SEQUENCE finish_attempts')
    db(ws, sql.SQL('''CREATE FUNCTION fail_finish_attempt() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            IF nextval({sequence}) <= {failures} THEN
                RAISE EXCEPTION USING ERRCODE={state}, CONSTRAINT={constraint}, MESSAGE='private injected failure';
            END IF;
            RETURN NEW;
        END; $$;
        CREATE TRIGGER fail_finish_attempt AFTER INSERT ON payments FOR EACH ROW EXECUTE FUNCTION fail_finish_attempt();''').format(
        sequence=sql.Literal(ws.settings.schema + '.finish_attempts'), failures=sql.Literal(failures),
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
    response = finish(ws, trip['rental_id'], key=key)
    assert response.status_code == status, response.text
    attempts = min(failures + 1, 3) if sqlstate in ('40001', '40P01') or constraint in (
        'rentals_user_id_finish_key_key', 'payments_rental_id_request_key_key') else 1
    assert db(ws, 'SELECT last_value,is_called FROM finish_attempts')[0] == (attempts, True)
    assert all(conn.closed for conn in connections)
    if status != 200:
        assert response.json()['code'] == code
        assert state(ws) == before
    db(ws, 'DROP TRIGGER fail_finish_attempt ON payments')
    result = finish(ws, trip['rental_id'], key=key)
    assert result.status_code == 200
    if status == 200:
        assert result.json() == response.json()
    assert db(ws, 'SELECT count(*) FROM payments')[0][0] == 1


@pytest.mark.parametrize('params', [{}, {'from': PERIOD['from']}, {'to': PERIOD['to']},
    {'from': '2026-01-01T00:00:00', 'to': PERIOD['to']},
    {'from': PERIOD['to'], 'to': PERIOD['from']}, {'from': PERIOD['from'], 'to': PERIOD['from']},
    {**PERIOD, 'min_rentals': '1'}, {**PERIOD, 'limit': '1'}, {**PERIOD, 'actor_id': '1'},
    {**PERIOD, 'from': 'yesterday'}, {**PERIOD, 'to': 'infinity'},
])
def test_revenue_requires_valid_period_and_rejects_other_parameters(workspace, params):
    response = revenue(workspace, params)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'


def test_report_access_and_unimplemented_ids(workspace):
    ws = workspace
    assert ws.client.get('/reports/4', params=PERIOD).status_code == 401
    assert revenue(ws, headers=ws.client_headers).status_code == 403
    for report_id in (10, 11):
        assert revenue(ws, params={}, report_id=report_id).status_code == 404


def test_revenue_matches_independent_control_sql_and_moscow_boundaries(deployment):
    ws = SimpleNamespace(settings=deployment)
    db(ws, (Path(__file__).parent / 'control.sql').read_text(encoding='utf-8'))
    admin = account_data()
    provision_admin(deployment, RegisterRequest.model_validate(admin), *operator())
    with TestClient(create_app(deployment)) as client:
        ws.client, ws.headers = client, login_headers(client, admin)
        period = {'from': '2025-01-01T00:00:00+03:00', 'to': '2025-04-01T00:00:00+03:00'}
        assert revenue(ws, period).json() == {'report_id': 4, 'items': [
            {'month': '2025-01-01', 'revenue': '500.00'}, {'month': '2025-02-01', 'revenue': '600.00'}]}
        db(ws, "UPDATE payments SET attempted_at='2025-01-31T21:00:00Z' WHERE rental_id=3")
        exact = '2025-02-01T00:00:00+03:00'
        assert revenue(ws, {'from': '2025-01-31T20:59:59Z', 'to': exact}).json()['items'] == []
        assert revenue(ws, {'from': exact, 'to': '2025-02-01T00:00:00.000001+03:00'}).json()['items'] == [
            {'month': '2025-02-01', 'revenue': '600.00'}]


def test_report_permissions_search_path_and_repeated_acl(fleet):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1]).json()
    assert finish(ws, trip['rental_id']).status_code == 200
    before = state(ws)
    for _ in range(2):
        prepare_database(ws.settings.schema, ws.settings.password)
    assert state(ws) == before
    assert revenue(ws).json()['items'][0]['revenue'] == '99.90'
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        for command in ('UPDATE payments SET amount=0', 'UPDATE payment_simulator_config SET decline=true',
                        'REFRESH MATERIALIZED VIEW mv_monthly_revenue'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(command)
        signature = ws.settings.schema + '.report_monthly_revenue(bigint,timestamptz,timestamptz)'
        assert conn.execute("SELECT has_function_privilege('public',%s,'EXECUTE')", (signature,)).fetchone() == (False,)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)')
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')", (ws.regular_id,))
        conn.execute('SET search_path=pg_temp,public')
        statement = sql.SQL('SELECT * FROM {}.report_monthly_revenue(%s,%s,%s)').format(sql.Identifier(ws.settings.schema))
        with pytest.raises(psycopg.errors.RaiseException, match='FORBIDDEN'):
            conn.execute(statement, (ws.regular_id, PERIOD['from'], PERIOD['to']))
        with pytest.raises(psycopg.errors.RaiseException, match='INVALID_QUERY'):
            conn.execute(statement, (ws.admin_id, PERIOD['to'], PERIOD['from']))


def test_openapi_exposes_finish_receipt_and_revenue_contracts(workspace):
    document = workspace.client.get('/openapi.json').json()
    operation = document['paths']['/rentals/{id}/finish']['post']
    assert operation['security'] == [{'BearerAuth': []}]
    header = next(p for p in operation['parameters'] if p['in'] == 'header')
    assert header['required'] and header['schema']['format'] == 'uuid'
    assert set(operation['responses']) >= {'200', '401', '403', '404', '409', '422', '500', '503'}
    report = document['paths']['/reports/{report_id}']['get']
    assert report['security'] == [{'BearerAuth': []}]
    assert {p['name'] for p in report['parameters'] if p['required']} == {'report_id'}
    assert {'from', 'to'} <= {p['name'] for p in report['parameters']}
    assert document['components']['schemas']['RentalFinish']['examples']
    assert document['components']['schemas']['RevenueReport']['examples']
