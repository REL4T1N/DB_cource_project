"""TB05: real HTTP, restricted PostgreSQL LOGIN, concurrent start and transaction replay."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from scripts.manage_db import prepare_database
from test_administration import account_data, deployment, login_headers, operator, workspace
from test_verifications import document


def db(ws, statement, parameters=()):
    with psycopg.connect() as conn:
        conn.execute(sql.SQL('SET LOCAL search_path={}').format(sql.Identifier(ws.settings.schema)))
        cursor = conn.execute(statement, parameters)
        return cursor.fetchall() if cursor.description else None


def approve(ws, headers=None, user_id=None):
    headers = headers or ws.client_headers
    user_id = user_id or ws.regular_id
    response = ws.client.put('/me/driving-license', json=document(categories=['B']), headers=headers)
    assert response.status_code == 200, response.text
    response = ws.client.post(f'/admin/verifications/{user_id}/decision', headers=ws.headers,
                              json={'decision': 'approve', 'expected_version': response.json()['review_version']})
    assert response.status_code == 200, response.text


@pytest.fixture
def fleet(workspace):
    ws = workspace
    approve(ws)
    brand = db(ws, "INSERT INTO brands(name) VALUES ('TB05') RETURNING id")[0][0]
    model = db(ws, "INSERT INTO models(brand_id,name,category) VALUES (%s,'Model','B') RETURNING id", (brand,))[0][0]
    vehicles = []
    for i in range(3):
        vehicles.append(db(ws, """INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,
            fuel_type,fuel_level,kilometrage,status,commissioned_at)
            VALUES (%s,%s,%s,2024,'petrol',80,%s,'available',clock_timestamp()) RETURNING id""",
            (model, f'TB05-{i}', f'{i + 1:017d}', 100 + i))[0][0])
    tariffs = [db(ws, "INSERT INTO tariffs(name,billing_mode,unit_rate) VALUES (%s,%s,%s) RETURNING id",
                   (f'Tariff {mode}', mode, '9.99'))[0][0] for mode in ('minute', 'km')]
    services = [db(ws, "INSERT INTO services(name,price) VALUES (%s,%s) RETURNING id",
                    (f'Service {i}', price))[0][0] for i, price in enumerate(('123456789012.34', '50.00'))]
    ws.vehicles, ws.tariffs, ws.services = vehicles, tariffs, services
    ws.brand, ws.model = brand, model
    return ws


def start(ws, *, headers=None, key=None, **changes):
    return ws.client.post('/rentals', headers={**(headers or ws.client_headers),
        'Idempotency-Key': str(key or uuid4())}, json={
        'vehicle_id': ws.vehicles[0], 'tariff_id': ws.tariffs[0], **changes})


def business_state(ws):
    return db(ws, """SELECT
        (SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM rentals r),
        (SELECT jsonb_agg(to_jsonb(v) ORDER BY id) FROM vehicles v),
        (SELECT jsonb_agg(to_jsonb(s) ORDER BY rental_id,service_id) FROM rental_services s),
        (SELECT jsonb_agg(to_jsonb(p) ORDER BY user_id,promocode_id) FROM user_promocodes p),
        (SELECT jsonb_agg(to_jsonb(a) ORDER BY id) FROM audit_log a)""")


def test_catalog_start_history_card_and_normalized_replay(fleet):
    ws = fleet
    before = business_state(ws)
    catalog = ws.client.get('/vehicles/available', headers=ws.client_headers).json()
    assert catalog['total'] == 3 and catalog['limit'] == 20 and catalog['offset'] == 0
    assert [v['id'] for v in catalog['items']] == ws.vehicles
    assert catalog['items'][0]['tariffs'][0]['unit_rate'] == '9.99'
    assert catalog['items'][0]['tariffs'][0]['currency'] == 'RUB'
    tariffs = ws.client.get(f'/vehicles/{ws.vehicles[0]}/tariffs?sort=-id&limit=1', headers=ws.client_headers).json()
    assert tariffs['total'] == 2 and tariffs['items'][0]['id'] == ws.tariffs[-1]
    services = ws.client.get('/services', headers=ws.client_headers).json()
    assert services['items'][0]['price'] == '123456789012.34'
    assert business_state(ws) == before  # Catalog reads do not reserve a vehicle.
    key = uuid4()
    response = start(ws, key=key, service_ids=list(reversed(ws.services)), promo_code='  ')
    assert response.status_code == 201, response.text
    trip = response.json()
    assert trip['status'] == 'active' and trip['vehicle_id'] == ws.vehicles[0]
    assert trip['tariff_id'] == ws.tariffs[0] and trip['start_km'] == 100 and trip['start_fuel'] == 80
    assert trip['unit_rate'] == '9.99' and trip['start_time'].endswith('+03:00')
    assert trip['service_snapshots'][0] == {'service_id': ws.services[0], 'unit_price': '123456789012.34'}
    committed = business_state(ws)
    assert start(ws, key=key, service_ids=ws.services).json() == trip
    assert business_state(ws) == committed
    changed = start(ws, key=key, tariff_id=ws.tariffs[1], service_ids=ws.services)
    assert changed.status_code == 409 and changed.json() == {'code': 'KEY_REUSED', 'field': 'request_key'}
    assert business_state(ws) == committed
    assert db(ws, "SELECT count(*) FROM rentals WHERE status='active'")[0][0] == 1
    assert ws.client.get('/vehicles/available', headers=ws.client_headers).json()['total'] == 2
    assert ws.client.get(f'/vehicles/{ws.vehicles[0]}/tariffs', headers=ws.client_headers).json()['total'] == 0
    assert ws.client.get('/vehicles/9223372036854775807/tariffs', headers=ws.client_headers).status_code == 404
    history = ws.client.get('/rentals', headers=ws.client_headers).json()
    card = ws.client.get(f"/rentals/{trip['rental_id']}", headers=ws.client_headers).json()
    assert history['total'] == 1 and history['items'] == [card]
    assert card['payment_history'] == [] and card['payment_attempts'] == 0
    assert card['debt'] == '0.00' and card['paid'] == '0.00'
    assert card['services'][0]['price'] == '123456789012.34'
    assert not {'start_key', 'finish_key', 'start_payload', 'finish_payload', 'password_hash'} & card.keys()
    assert ws.client.get('/rentals?offset=10', headers=ws.client_headers).json() == {
        'items': [], 'limit': 20, 'offset': 10, 'total': 1}
    assert ws.client.get('/rentals', params={'from': trip['start_time']}, headers=ws.client_headers).json()['total'] == 1
    assert ws.client.get('/rentals', params={'to': trip['start_time']}, headers=ws.client_headers).json()['total'] == 0
    assert db(ws, "SELECT DISTINCT actor_id FROM audit_log WHERE entity='rentals'") == [(ws.regular_id,)]


@pytest.mark.demo
def test_owner_scope_role_and_fresh_eligibility(fleet):
    ws = fleet
    other = account_data()
    other_id = ws.client.post('/auth/register', json=other).json()['id']
    headers = login_headers(ws.client, other)
    before = business_state(ws)
    assert start(ws, headers=headers).status_code == 403
    assert start(ws, headers=ws.headers).json() == {'code': 'FORBIDDEN'}
    assert business_state(ws) == before
    trip = start(ws).json()
    assert ws.client.get(f"/rentals/{trip['rental_id']}", headers=headers).status_code == 404
    assert ws.client.get('/rentals/9223372036854775807', headers=headers).status_code == 404
    assert ws.client.get('/rentals', headers=headers).json()['total'] == 0
    assert ws.client.get(f'/rentals?user_id={ws.regular_id}', headers=headers).status_code == 422
    assert ws.client.get(f'/rentals?user_id={other_id}', headers=ws.client_headers).status_code == 422
    assert ws.client.get('/rentals', headers=ws.headers).json()['total'] == 1
    assert ws.client.get(f'/rentals?user_id={other_id}', headers=ws.headers).json()['total'] == 0
    assert ws.client.get(f"/rentals/{trip['rental_id']}", headers=ws.headers).status_code == 200
    db(ws, "UPDATE users SET verification_status='blocked' WHERE id=%s", (ws.regular_id,))
    assert ws.client.get('/rentals', headers=ws.client_headers).json()['total'] == 1
    assert ws.client.get(f"/rentals/{trip['rental_id']}", headers=ws.client_headers).status_code == 200
    before = business_state(ws)
    assert start(ws, vehicle_id=ws.vehicles[1]).status_code == 403
    assert business_state(ws) == before


@pytest.mark.parametrize('route', ['/vehicles/available', '/vehicles/1/tariffs', '/services', '/rentals', '/rentals/1'])
def test_catalog_and_history_require_authentication(workspace, route):
    assert workspace.client.get(route).status_code == 401


def test_catalog_filters_sorting_disabled_offers_and_no_reservation(fleet):
    ws = fleet
    headers = ws.client_headers
    response = ws.client.get('/vehicles/available', params={'brand_id': ws.brand, 'model_id': ws.model,
        'fuel_type': 'petrol', 'sort': '-fuel_level', 'limit': 1, 'offset': 1}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 3 and response.json()['items'][0]['id'] == ws.vehicles[1]
    assert ws.client.get('/vehicles/available?fuel_type=electric', headers=headers).json()['total'] == 0
    assert ws.client.get('/services?name=VICE%200&sort=-price', headers=headers).json()['total'] == 1
    assert ws.client.get('/services?name=%25', headers=headers).json()['total'] == 0  # Literal substring.
    db(ws, 'UPDATE services SET enabled=false WHERE id=%s', (ws.services[1],))
    assert ws.client.get('/services', headers=headers).json()['total'] == 1
    assert ws.client.get('/services?enabled=false', headers=headers).json()['total'] == 0
    before = business_state(ws)
    result = start(ws, service_ids=[ws.services[1]])
    assert result.status_code == 422 and result.json()['code'] == 'INVALID_SERVICES'
    assert business_state(ws) == before
    db(ws, 'UPDATE tariffs SET enabled=false WHERE id=%s', (ws.tariffs[0],))
    result = start(ws)
    assert result.status_code == 409 and result.json()['code'] == 'TARIFF_UNAVAILABLE'
    assert business_state(ws) == before
    db(ws, 'UPDATE tariffs SET enabled=false')
    assert ws.client.get('/vehicles/available', headers=headers).json()['total'] == 0
    assert ws.client.get(f'/vehicles/{ws.vehicles[0]}/tariffs', headers=headers).json()['total'] == 0


@pytest.mark.parametrize('changes', [
    {'vehicle_id': True}, {'vehicle_id': 1.0}, {'vehicle_id': '1'}, {'vehicle_id': 0},
    {'vehicle_id': 2**63}, {'tariff_id': False}, {'tariff_id': 1.2}, {'tariff_id': None},
    {'service_ids': [True]}, {'service_ids': ['1']}, {'service_ids': [1.0]}, {'service_ids': [None]},
    {'service_ids': [[1]]}, {'service_ids': None}, {'promo_code': 1}, {'promo_code': 'bad\x00code'},
    {'actor_id': 1}, {'user_id': 1}, {'status': 'active'},
])
def test_strict_start_validation_without_changes(fleet, changes):
    before = business_state(fleet)
    response = start(fleet, **changes)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'
    assert business_state(fleet) == before


def test_header_body_required_and_business_errors(fleet):
    ws = fleet
    body = {'vehicle_id': ws.vehicles[0], 'tariff_id': ws.tariffs[0]}
    for key in (None, '', 'not-a-uuid', '1'):
        headers = dict(ws.client_headers)
        if key is not None:
            headers['Idempotency-Key'] = key
        assert ws.client.post('/rentals', json=body, headers=headers).status_code == 422
    for field in body:
        assert ws.client.post('/rentals', json={k: v for k, v in body.items() if k != field},
                              headers={**ws.client_headers, 'Idempotency-Key': str(uuid4())}).status_code == 422
    for changes, status, code in [({'service_ids': [ws.services[0]] * 2}, 422, 'DUPLICATE_SERVICES'),
                                  ({'service_ids': [2**63-1]}, 422, 'INVALID_SERVICES'),
                                  ({'promo_code': 'UNKNOWN'}, 422, 'INVALID_PROMOCODE'),
                                  ({'tariff_id': 2**63-1}, 404, 'TARIFF_NOT_FOUND'),
                                  ({'vehicle_id': 2**63-1}, 404, 'NOT_FOUND')]:
        before = business_state(ws)
        response = start(ws, **changes)
        assert response.status_code == status and response.json()['code'] == code
        assert business_state(ws) == before


@pytest.mark.parametrize('route', [
    '/vehicles/available?status=available', '/vehicles/available?brand_id=true',
    '/vehicles/available?model_id=1.5', '/vehicles/available?sort=brand',
    '/vehicles/available?limit=101', '/vehicles/available?offset=-1',
    '/services?enabled=maybe', '/services?sort=unit_rate', '/services?actor_id=1',
    '/rentals?from=2026-01-01T00:00:00', '/rentals?from=2026-02-01T00:00:00Z&to=2026-01-01T00:00:00Z',
    '/rentals?status=other', '/rentals?sort=vehicle_id', '/rentals?user_id=0',
    '/rentals/1?user_id=1', '/rentals/1.0', '/rentals/true', '/rentals/9223372036854775808',
    '/vehicles/0/tariffs', '/vehicles/1/tariffs?sort=name', '/vehicles/1/tariffs?enabled=true',
])
def test_invalid_collection_parameters_are_rejected(workspace, route):
    response = workspace.client.get(route, headers=workspace.client_headers)
    assert response.status_code == 422, response.text
    assert response.json()['code'] == 'VALIDATION_ERROR'


def test_two_http_clients_compete_at_operation_barrier_without_spending_loser_promo(fleet, monkeypatch):
    ws = fleet
    other = account_data()
    other_id = ws.client.post('/auth/register', json=other).json()['id']
    other_headers = login_headers(ws.client, other)
    approve(ws, other_headers, other_id)
    promo_id = db(ws, """INSERT INTO promocodes(code,percent,valid_from,valid_until)
        VALUES ('RACE',20,clock_timestamp()-interval '1 day',clock_timestamp()+interval '1 day') RETURNING id""")[0][0]
    for user_id in (ws.regular_id, other_id):
        db(ws, 'INSERT INTO user_promocodes(user_id,promocode_id,assigned_at) VALUES (%s,%s,clock_timestamp())', (user_id, promo_id))
    barrier = Barrier(2)
    original = ws.client.app.state.rentals.start

    def synchronized(*args):
        barrier.wait(timeout=10)  # Both authenticated requests have reached the business operation.
        return original(*args)

    monkeypatch.setattr(ws.client.app.state.rentals, 'start', synchronized)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda headers: start(ws, headers=headers, service_ids=ws.services,
                                                       promo_code=' race '), [ws.client_headers, other_headers]))
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert next(r for r in responses if r.status_code == 409).json() == {
        'code': 'VEHICLE_UNAVAILABLE', 'field': 'vehicle_id'}
    assert db(ws, 'SELECT count(*) FROM rentals')[0][0] == 1
    assert db(ws, 'SELECT count(*) FROM rental_services')[0][0] == 2
    assert db(ws, 'SELECT count(*) FROM user_promocodes WHERE used_at IS NOT NULL')[0][0] == 1
    assert db(ws, "SELECT count(*) FROM audit_log WHERE entity='rentals'")[0][0] == 1


def test_same_key_concurrent_http_requests_return_one_original_start(fleet, monkeypatch):
    ws = fleet
    key = uuid4()
    barrier = Barrier(2)
    original = ws.client.app.state.rentals.start

    def synchronized(*args):
        barrier.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(ws.client.app.state.rentals, 'start', synchronized)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: start(ws, key=key, service_ids=ws.services), range(2)))
    assert [r.status_code for r in responses] == [201, 201]
    assert responses[0].json() == responses[1].json()
    assert db(ws, 'SELECT count(*) FROM rentals')[0][0] == 1
    assert db(ws, 'SELECT count(*) FROM rental_services')[0][0] == 2


def test_history_filtering_and_stable_pages_for_equal_timestamps(fleet):
    ws = fleet
    ids = []
    for vehicle in ws.vehicles:
        trip = start(ws, vehicle_id=vehicle, tariff_id=ws.tariffs[1]).json()
        ids.append(trip['rental_id'])
        db(ws, "UPDATE rentals SET start_time='2026-01-01T12:00:00+03:00' WHERE id=%s", (ids[-1],))
        assert ws.client.post(f'/rentals/{ids[-1]}/finish',
            headers={**ws.client_headers, 'Idempotency-Key': str(uuid4())},
            json={'end_km': trip['start_km'], 'end_fuel': 80}).status_code == 200
    for sort, expected in (('-start_time', list(reversed(ids))), ('start_time', ids),
                           ('-id', list(reversed(ids))), ('id', ids)):
        actual = []
        for offset in range(3):
            page = ws.client.get('/rentals', params={'sort': sort, 'offset': offset, 'limit': 1},
                                 headers=ws.client_headers).json()
            assert page['total'] == 3
            actual.append(page['items'][0]['id'])
        assert actual == expected
    assert ws.client.get('/rentals?status=active', headers=ws.client_headers).json()['total'] == 0
    filtered = ws.client.get('/rentals', params={'status': 'completed', 'vehicle_id': ws.vehicles[1]},
                             headers=ws.client_headers).json()
    assert filtered['total'] == 1 and filtered['items'][0]['id'] == ids[1]


@pytest.mark.parametrize('sqlstate,constraint,failures,status,code', [
    ('40001', '', 1, 201, None), ('40P01', '', 2, 201, None),
    ('40001', '', 3, 503, 'TEMPORARILY_UNAVAILABLE'), ('40P01', '', 3, 503, 'TEMPORARILY_UNAVAILABLE'),
    ('23505', 'rentals_user_id_start_key_key', 1, 201, None),
    ('23505', 'one_active_client', 1, 201, None), ('23505', 'one_active_vehicle', 1, 201, None),
    ('23505', 'one_active_vehicle', 3, 409, 'VEHICLE_UNAVAILABLE'),
    ('23505', 'one_active_client', 3, 409, 'ACTIVE_RENTAL'),
    ('23505', 'rentals_user_id_start_key_key', 3, 409, 'KEY_REUSED'),
    ('23505', 'unknown_unique', 3, 500, 'INTERNAL_ERROR'),
    ('42501', '', 3, 500, 'INTERNAL_ERROR'), ('XX000', '', 3, 500, 'INTERNAL_ERROR'),
])
def test_real_transaction_failures_retry_only_allowed_states_and_rollback(fleet, sqlstate, constraint,
                                                                          failures, status, code, monkeypatch):
    ws = fleet
    promo_id = db(ws, """INSERT INTO promocodes(code,percent,valid_from,valid_until)
        VALUES ('RETRY',20,clock_timestamp()-interval '1 day',clock_timestamp()+interval '1 day') RETURNING id""")[0][0]
    db(ws, 'INSERT INTO user_promocodes(user_id,promocode_id,assigned_at) VALUES (%s,%s,clock_timestamp())',
       (ws.regular_id, promo_id))
    # A sequence survives ROLLBACK and counts attempts; the trigger runs after business writes.
    db(ws, 'CREATE SEQUENCE retry_attempts')
    db(ws, sql.SQL('''CREATE FUNCTION fail_start() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            IF nextval({sequence}) <= {failures} THEN
                RAISE EXCEPTION USING ERRCODE={state}, CONSTRAINT={constraint}, MESSAGE='private injected failure';
            END IF;
            RETURN NEW;
        END; $$;
        CREATE TRIGGER fail_start AFTER UPDATE ON vehicles FOR EACH ROW EXECUTE FUNCTION fail_start();''').format(
        sequence=sql.Literal(ws.settings.schema + '.retry_attempts'), failures=sql.Literal(failures),
        state=sql.Literal(sqlstate), constraint=sql.Literal(constraint)))
    before = business_state(ws)
    connections = []
    connect = psycopg.connect

    def tracked_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        if kwargs.get('user') == ws.settings.user:
            connections.append(conn)
        return conn

    monkeypatch.setattr(psycopg, 'connect', tracked_connect)
    key = uuid4()
    response = start(ws, key=key, service_ids=ws.services, promo_code='retry')
    assert response.status_code == status, response.text
    expected_attempts = min(failures + 1, 3) if sqlstate in ('40001', '40P01') or constraint in (
        'one_active_vehicle', 'one_active_client', 'rentals_user_id_start_key_key') else 1
    assert db(ws, 'SELECT last_value,is_called FROM retry_attempts')[0] == (expected_attempts, True)
    assert all(conn.closed for conn in connections)
    assert 'private injected failure' not in response.text
    if status == 201:
        assert db(ws, 'SELECT count(*) FROM rentals')[0][0] == 1
        assert db(ws, 'SELECT count(*) FROM rental_services')[0][0] == 2
        assert db(ws, 'SELECT start_key FROM rentals')[0][0] == key
        assert db(ws, 'SELECT count(*) FROM user_promocodes WHERE used_at IS NOT NULL')[0][0] == 1
    else:
        assert response.json()['code'] == code
        assert business_state(ws) == before
    db(ws, 'DROP TRIGGER fail_start ON vehicles')
    # A failed transaction's original key remains usable; a successful one replays.
    retry = start(ws, key=key, service_ids=ws.services, promo_code='RETRY')
    assert retry.status_code == 201
    if status == 201:
        assert retry.json() == response.json()
    assert db(ws, 'SELECT count(*) FROM rentals')[0][0] == 1
    with connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        assert conn.execute("SELECT current_setting('app.actor_id',true)").fetchone()[0] in ('', None)
        assert conn.execute('SHOW transaction_isolation').fetchone()[0] == 'read committed'


def test_repeat_migrations_preserve_start_and_restore_feature_acl(fleet):
    ws = fleet
    key = uuid4()
    rental_id = start(ws, key=key).json()['rental_id']
    before = business_state(ws)
    prepare_database(ws.settings.schema, ws.settings.password)
    prepare_database(ws.settings.schema, ws.settings.password)
    replay = start(ws, key=key)
    assert replay.status_code == 201 and replay.json()['rental_id'] == rental_id
    assert business_state(ws) == before
    assert ws.client.get('/health').status_code == 200
    assert ws.client.get('/vehicles/available', headers=ws.client_headers).status_code == 200
    assert ws.client.get(f'/vehicles/{ws.vehicles[1]}/tariffs', headers=ws.client_headers).status_code == 200
    assert ws.client.get(f'/rentals/{rental_id}', headers=ws.client_headers).status_code == 200
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        for command in ('UPDATE vehicles SET commissioned_at=now()', 'DELETE FROM payments', 'UPDATE rentals SET start_km=0',
                        'DELETE FROM audit_log'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(command)


def test_completed_details_keep_services_payments_and_current_debt_independent(fleet):
    ws = fleet
    rental_id = start(ws, service_ids=ws.services).json()['rental_id']
    db(ws, "UPDATE payment_simulator_config SET decline=true")
    assert ws.client.post(f'/rentals/{rental_id}/finish',
        headers={**ws.client_headers, 'Idempotency-Key': str(uuid4())},
        json={'end_km': 100, 'end_fuel': 80}).status_code == 200
    card = ws.client.get(f'/rentals/{rental_id}', headers=ws.client_headers).json()
    price = Decimal(card['price'])
    assert card['status'] == 'completed' and len(card['services']) == 2
    assert card['payment_attempts'] == 1 and card['debt'] == card['price']
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    assert ws.client.post(f'/rentals/{rental_id}/payments',
        headers={**ws.client_headers, 'Idempotency-Key': str(uuid4())}).status_code == 201
    card = ws.client.get(f'/rentals/{rental_id}', headers=ws.client_headers).json()
    assert card['payment_attempts'] == 2 and len(card['payment_history']) == 2
    assert card['debt'] == '0.00' and Decimal(card['paid']) == price
    assert card['services'][0]['price'] == '123456789012.34'


def test_openapi_exposes_new_contracts(workspace):
    paths = workspace.client.get('/openapi.json').json()['paths']
    for path in ('/vehicles/available', '/vehicles/{id}/tariffs', '/services', '/rentals', '/rentals/{id}'):
        assert paths[path]['get']['security'] == [{'BearerAuth': []}]
    operation = paths['/rentals']['post']
    header = next(p for p in operation['parameters'] if p['in'] == 'header')
    assert header['name'] == 'Idempotency-Key' and header['required']
    assert header['schema']['format'] == 'uuid'
    assert set(operation['responses']) >= {'201', '403', '409', '422', '500', '503'}
