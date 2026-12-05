"""TB07: administrative maintenance, fuel boundaries, replay, locks and rollback on real PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from scripts.manage_db import prepare_database
from test_administration import deployment, workspace
from test_rentals_api import db, fleet, start
from test_finish_api import finish, state
from test_verifications import wait_for_lock


def open_job(ws, *, key=None, **changes):
    return ws.client.post('/maintenance', headers={**ws.headers, 'Idempotency-Key': str(key or uuid4())},
                          json={'vehicle_id': ws.vehicles[0], 'reason': 'Planned inspection', **changes})


def close_job(ws, job_id, *, key=None, **changes):
    return ws.client.post(f'/maintenance/{job_id}/close', headers={**ws.headers, 'Idempotency-Key': str(key or uuid4())},
                          json={'end_km': 110, 'end_fuel': 15, **changes})


def card(ws, job_id):
    response = ws.client.get(f'/maintenance/{job_id}', headers=ws.headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('decline', [False, True])
def test_auto_maintenance_read_close_and_original_finish_replay(fleet, decline):
    ws = fleet
    trip = start(ws, tariff_id=ws.tariffs[1]).json()
    db(ws, 'UPDATE payment_simulator_config SET decline=%s', (decline,))
    key = uuid4()
    receipt = finish(ws, trip['rental_id'], key=key, end_fuel=14).json()
    job_id = receipt['maintenance_id']
    viewed = card(ws, job_id)
    assert viewed['origin'] == 'auto_low_fuel' and viewed['reason'] == 'low_fuel'
    assert viewed['source_rental_id'] == trip['rental_id']
    assert viewed['opened_by'] is None and viewed['closed_by'] is None
    assert viewed['state'] == 'open' and viewed['vehicle_status'] == 'maintenance'
    assert viewed['kilometrage'] == 110 and viewed['fuel_level'] == 14
    assert viewed['closed_at'] is None and viewed['close_km'] is None and viewed['close_fuel'] is None
    assert not {'open_key', 'close_key'} & viewed.keys()
    page = ws.client.get('/maintenance?state=open&origin=auto_low_fuel', headers=ws.headers).json()
    assert page['items'] == [viewed] and page['total'] == 1
    before = state(ws)
    error = close_job(ws, job_id, end_fuel=14)
    assert error.status_code == 409 and error.json() == {'code': 'FUEL_TOO_LOW', 'field': 'end_fuel'}
    assert state(ws) == before
    response = close_job(ws, job_id, end_km=111)
    assert response.status_code == 200, response.text
    closed = response.json()
    assert closed['maintenance_id'] == job_id and closed['vehicle_id'] == ws.vehicles[0]
    assert closed['close_km'] == 111 and closed['close_fuel'] == 15 and closed['vehicle_status'] == 'available'
    assert closed['closed_at'].endswith('+03:00')
    viewed = card(ws, job_id)
    assert viewed['state'] == 'closed' and viewed['closed_by'] == ws.admin_id
    assert viewed['closed_at'] == closed['closed_at']
    assert viewed['close_km'] == 111 and viewed['close_fuel'] == 15
    available = ws.client.get('/vehicles/available', headers=ws.client_headers).json()['items']
    car = next(v for v in available if v['id'] == ws.vehicles[0])
    assert car['kilometrage'] == 111 and car['fuel_level'] == 15
    after = state(ws)
    assert finish(ws, trip['rental_id'], key=key, end_fuel=14).json() == receipt
    assert state(ws) == after
    assert db(ws, 'SELECT count(*) FROM maintenance')[0][0] == 1


def test_manual_open_close_replays_after_new_job_preserve_original_results(fleet):
    ws = fleet
    key = uuid4()
    response = open_job(ws, key=key, reason='  Planned inspection  ')
    assert response.status_code == 201, response.text
    opened = response.json()
    job_id = opened['maintenance_id']
    assert opened['reason'] == 'Planned inspection' and opened['origin'] == 'manual'
    assert opened['vehicle_id'] == ws.vehicles[0] and opened['vehicle_status'] == 'maintenance'
    assert opened['opened_at'].endswith('+03:00')
    viewed = card(ws, job_id)
    assert viewed['opened_by'] == ws.admin_id and viewed['source_rental_id'] is None
    before = state(ws)
    assert open_job(ws, key=key).json() == opened
    assert state(ws) == before
    for changes in ({'reason': 'Changed'}, {'vehicle_id': ws.vehicles[1]}):
        result = open_job(ws, key=key, **changes)
        assert result.status_code == 409 and result.json()['code'] == 'KEY_REUSED'
    assert open_job(ws).json()['code'] == 'VEHICLE_UNAVAILABLE'
    # Opening and closing have independent UUID scopes: the same UUID is valid for both.
    closed = close_job(ws, job_id, key=key).json()
    assert closed['vehicle_status'] == 'available'
    assert close_job(ws, job_id).json()['code'] == 'ALREADY_CLOSED'
    assert close_job(ws, job_id, key=key, end_km=111).json()['code'] == 'KEY_REUSED'
    assert close_job(ws, job_id, key=key, end_fuel=16).json()['code'] == 'KEY_REUSED'
    next_job = open_job(ws).json()
    assert next_job['maintenance_id'] != job_id
    before = state(ws)
    assert open_job(ws, key=key).json() == opened
    assert close_job(ws, job_id, key=key).json() == closed
    assert close_job(ws, next_job['maintenance_id'], key=key).json()['code'] == 'KEY_REUSED'
    assert state(ws) == before
    assert card(ws, next_job['maintenance_id'])['vehicle_status'] == 'maintenance'
    assert db(ws, 'SELECT count(*) FROM maintenance')[0][0] == 2
    assert db(ws, "SELECT actor_id FROM audit_log WHERE entity='vehicles' ORDER BY id")[-3:] == [(ws.admin_id,)] * 3


def test_filters_totals_and_stable_pages_for_equal_opened_at(fleet):
    ws = fleet
    ids = [open_job(ws, vehicle_id=v).json()['maintenance_id'] for v in ws.vehicles]
    db(ws, "UPDATE maintenance SET opened_at='2026-01-01T12:00:00+03:00'")
    assert close_job(ws, ids[1]).status_code == 200
    for sort, expected in (('id', ids), ('-id', ids[::-1]), ('opened_at', ids), ('-opened_at', ids[::-1])):
        actual = []
        for offset in range(3):
            page = ws.client.get('/maintenance', params={'sort': sort, 'limit': 1, 'offset': offset}, headers=ws.headers).json()
            assert page['total'] == 3 and page['limit'] == 1 and page['offset'] == offset
            actual.append(page['items'][0]['id'])
        assert actual == expected
    filtered = ws.client.get('/maintenance', params={'state': 'closed', 'vehicle_id': ws.vehicles[1], 'origin': 'manual'}, headers=ws.headers).json()
    assert filtered['total'] == 1 and filtered['items'][0]['id'] == ids[1]
    assert ws.client.get('/maintenance?state=open', headers=ws.headers).json()['total'] == 2
    assert ws.client.get('/maintenance?origin=auto_low_fuel', headers=ws.headers).json()['total'] == 0
    assert ws.client.get('/maintenance?offset=10', headers=ws.headers).json() == {'items': [], 'limit': 20, 'offset': 10, 'total': 3}


@pytest.mark.parametrize('method,path,body', [
    ('get', '/maintenance', None), ('get', '/maintenance/1', None),
    ('post', '/maintenance', {'vehicle_id': 1, 'reason': 'Inspection'}),
    ('post', '/maintenance/1/close', {'end_km': 100, 'end_fuel': 15}),
])
def test_clients_and_guests_cannot_read_or_change_maintenance(workspace, method, path, body):
    ws = workspace
    kwargs = {'json': body} if body is not None else {}
    before = state(ws)
    for headers, status in (({}, 401), (ws.client_headers, 403)):
        response = ws.client.request(method, path, headers={**headers, 'Idempotency-Key': str(uuid4())}, **kwargs)
        assert response.status_code == status
    assert state(ws) == before


@pytest.mark.parametrize('changes', [
    {'vehicle_id': True}, {'vehicle_id': '1'}, {'vehicle_id': 1.0}, {'vehicle_id': 0}, {'vehicle_id': 2**63},
    {'reason': ''}, {'reason': '  '}, {'reason': None}, {'reason': 1}, {'reason': 'bad\x00reason'},
    {'opened_by': 1}, {'origin': 'manual'}, {'state': 'open'}, {'actor_id': 1},
])
def test_invalid_open_body_cannot_write(fleet, changes):
    before = state(fleet)
    response = open_job(fleet, **changes)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'
    assert state(fleet) == before


@pytest.mark.parametrize('changes', [
    {'end_km': True}, {'end_km': '110'}, {'end_km': 110.0}, {'end_km': -1}, {'end_km': 2**31},
    {'end_fuel': False}, {'end_fuel': '15'}, {'end_fuel': 15.0}, {'end_fuel': -1}, {'end_fuel': 101},
    {'closed_by': 1}, {'close_km': 110}, {'vehicle_status': 'available'},
])
def test_invalid_close_body_cannot_write(fleet, changes):
    job_id = open_job(fleet).json()['maintenance_id']
    before = state(fleet)
    response = close_job(fleet, job_id, **changes)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'
    assert state(fleet) == before


@pytest.mark.parametrize('path', [
    '/maintenance?state=pending', '/maintenance?origin=other', '/maintenance?status=open',
    '/maintenance?sort=reason', '/maintenance?limit=0', '/maintenance?limit=101', '/maintenance?offset=-1',
    '/maintenance?vehicle_id=true', '/maintenance?vehicle_id=1.5', '/maintenance?vehicle_id=9223372036854775808',
    '/maintenance?actor_id=1', '/maintenance/0', '/maintenance/true', '/maintenance/1.0',
    '/maintenance/9223372036854775808', '/maintenance/1?actor_id=1',
])
def test_invalid_read_parameters(workspace, path):
    response = workspace.client.get(path, headers=workspace.headers)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'


def test_required_uuid_fields_missing_ids_and_decreasing_odometer(fleet):
    ws = fleet
    job_id = open_job(ws).json()['maintenance_id']
    before = state(ws)
    for path, body in (('/maintenance', {'vehicle_id': ws.vehicles[1], 'reason': 'Inspection'}),
                       (f'/maintenance/{job_id}/close', {'end_km': 110, 'end_fuel': 15})):
        for key in (None, '', 'not-a-uuid'):
            headers = dict(ws.headers)
            if key is not None:
                headers['Idempotency-Key'] = key
            assert ws.client.post(path, headers=headers, json=body).status_code == 422
        for missing in body:
            assert ws.client.post(path, headers={**ws.headers, 'Idempotency-Key': str(uuid4())},
                                  json={k: v for k, v in body.items() if k != missing}).status_code == 422
    assert ws.client.get('/maintenance/9223372036854775807', headers=ws.headers).status_code == 404
    assert close_job(ws, 2**63-1).json() == {'code': 'NOT_FOUND', 'field': 'maintenance_id'}
    assert open_job(ws, vehicle_id=2**63-1).json() == {'code': 'NOT_FOUND', 'field': 'vehicle_id'}
    for identifier in ('0', '-1', 'true', '1.0', '9223372036854775808'):
        assert close_job(ws, identifier).status_code == 422
    assert close_job(ws, job_id, end_km=99).json() == {'code': 'INVALID_ODOMETER', 'field': 'end_km'}
    assert state(ws) == before


@pytest.mark.parametrize('first', ['open', 'start'])
def test_manual_open_and_start_contend_for_same_vehicle_row(fleet, first):
    ws = fleet
    calls = {'open': lambda: open_job(ws), 'start': lambda: start(ws)}
    functions = {'open': 'open_maintenance', 'start': 'start_rental'}
    second = 'start' if first == 'open' else 'open'
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.vehicles WHERE id=%s FOR UPDATE').format(sql.Identifier(ws.settings.schema)), (ws.vehicles[0],))
        try:
            winning = pool.submit(calls[first])
            wait_for_lock(ws.settings, functions[first])
            losing = pool.submit(calls[second])
            wait_for_lock(ws.settings, functions[second])
        finally:
            blocker.commit()
        assert winning.result(timeout=10).status_code == 201
        response = losing.result(timeout=10)
        assert response.status_code == 409 and response.json()['code'] == 'VEHICLE_UNAVAILABLE'
    assert db(ws, 'SELECT count(*) FROM maintenance')[0][0] == (1 if first == 'open' else 0)
    assert db(ws, 'SELECT count(*) FROM rentals')[0][0] == (1 if first == 'start' else 0)
    assert db(ws, 'SELECT status FROM vehicles WHERE id=%s', (ws.vehicles[0],))[0][0] == ('maintenance' if first == 'open' else 'rented')


@pytest.mark.parametrize('operation', ['open', 'close'])
@pytest.mark.parametrize('same_object', [True, False])
def test_concurrent_same_key_replays_or_conflicts_without_partial_second_job(fleet, monkeypatch, operation, same_object):
    ws = fleet
    objects = ws.vehicles[:2]
    if operation == 'close':
        objects = [open_job(ws, vehicle_id=v).json()['maintenance_id'] for v in objects]
    if same_object:
        objects[1] = objects[0]
    barrier = Barrier(2)
    store = ws.client.app.state.maintenance
    original = getattr(store, operation)

    def synchronized(*args):
        barrier.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(store, operation, synchronized)
    key = uuid4()
    def attempt(object_id):
        return open_job(ws, key=key, vehicle_id=object_id) if operation == 'open' else close_job(ws, object_id, key=key)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(attempt, objects))
    success = 201 if operation == 'open' else 200
    assert sorted(r.status_code for r in responses) == ([success, success] if same_object else [success, 409])
    if same_object:
        assert responses[0].json() == responses[1].json()
    else:
        assert next(r for r in responses if r.status_code == 409).json()['code'] == 'KEY_REUSED'
    assert db(ws, 'SELECT count(*) FROM maintenance WHERE open_key=%s' if operation == 'open' else
                  'SELECT count(*) FROM maintenance WHERE close_key=%s', (key,))[0][0] == 1


@pytest.mark.parametrize('operation', ['open', 'close'])
def test_technical_error_rolls_back_job_vehicle_audit_and_key(fleet, operation):
    ws = fleet
    job_id = open_job(ws).json()['maintenance_id'] if operation == 'close' else None
    db(ws, """CREATE FUNCTION fail_job_update() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='private maintenance failure'; END; $$;
        CREATE TRIGGER fail_job_update BEFORE UPDATE ON vehicles FOR EACH ROW EXECUTE FUNCTION fail_job_update();""")
    before = state(ws)
    key = uuid4()
    attempt = lambda: open_job(ws, key=key) if operation == 'open' else close_job(ws, job_id, key=key)
    response = attempt()
    assert response.status_code == 500 and response.json() == {'code': 'INTERNAL_ERROR'}
    assert state(ws) == before
    db(ws, 'DROP TRIGGER fail_job_update ON vehicles')
    assert attempt().status_code == (201 if operation == 'open' else 200)
    assert db(ws, 'SELECT count(*) FROM maintenance')[0][0] == 1


@pytest.mark.parametrize('operation', ['open', 'close'])
@pytest.mark.parametrize('sqlstate,failures,expected', [('40001', 1, None), ('40P01', 2, None),
    ('40001', 3, 503), ('40P01', 3, 503), ('23505', 1, None), ('23505', 3, 409), ('42501', 3, 500)])
def test_transaction_retries_are_bounded_and_only_known_conflicts_retry(fleet, operation, sqlstate, failures, expected, monkeypatch):
    ws = fleet
    job_id = open_job(ws).json()['maintenance_id'] if operation == 'close' else None
    constraint = f'maintenance_{"opened_by_open" if operation == "open" else "closed_by_close"}_key_key'
    db(ws, 'CREATE SEQUENCE job_attempts')
    db(ws, sql.SQL('''CREATE FUNCTION fail_job_attempt() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN IF nextval({sequence}) <= {failures} THEN
            RAISE EXCEPTION USING ERRCODE={state}, CONSTRAINT={constraint}, MESSAGE='private injected failure';
        END IF; RETURN NEW; END; $$;
        CREATE TRIGGER fail_job_attempt AFTER UPDATE ON vehicles FOR EACH ROW EXECUTE FUNCTION fail_job_attempt();''').format(
        sequence=sql.Literal(ws.settings.schema + '.job_attempts'), failures=sql.Literal(failures),
        state=sql.Literal(sqlstate), constraint=sql.Literal(constraint)))
    before = state(ws)
    connections = []
    connect = psycopg.connect
    def tracked_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        if kwargs.get('user') == ws.settings.user:
            connections.append(conn)
        return conn
    monkeypatch.setattr(psycopg, 'connect', tracked_connect)
    key = uuid4()
    attempt = lambda: open_job(ws, key=key) if operation == 'open' else close_job(ws, job_id, key=key)
    response = attempt()
    assert response.status_code == (expected or (201 if operation == 'open' else 200)), response.text
    assert db(ws, 'SELECT last_value,is_called FROM job_attempts')[0] == (1 if sqlstate == '42501' else min(failures+1, 3), True)
    assert all(conn.closed for conn in connections)
    if expected:
        assert state(ws) == before
        assert response.json()['code'] == {503: 'TEMPORARILY_UNAVAILABLE', 409: 'KEY_REUSED', 500: 'INTERNAL_ERROR'}[expected]
    db(ws, 'DROP TRIGGER fail_job_attempt ON vehicles')
    replay = attempt()
    assert replay.status_code == (201 if operation == 'open' else 200)
    if not expected:
        assert replay.json() == response.json()


def test_checked_reads_survive_repeat_acl_and_ignore_temporary_users(fleet):
    ws = fleet
    job_id = open_job(ws).json()['maintenance_id']
    before = state(ws)
    for _ in range(2):
        prepare_database(ws.settings.schema, ws.settings.password)
    assert state(ws) == before
    assert card(ws, job_id)['state'] == 'open'
    assert ws.client.get('/maintenance', headers=ws.headers).json()['total'] == 1
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        for statement in ('SELECT * FROM maintenance', 'SELECT * FROM v_maintenance_details', 'DELETE FROM audit_log'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)')
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')", (ws.regular_id,))
        conn.execute('SET search_path=pg_temp,public')
        for name, args in (('get_maintenance_card', (ws.regular_id, job_id)),
                           ('list_maintenance', (ws.regular_id, None, None, None, 20, 0, 'id'))):
            statement = sql.SQL('SELECT * FROM {}.{}({})').format(sql.Identifier(ws.settings.schema), sql.Identifier(name),
                sql.SQL(',').join(sql.Placeholder() for _ in args))
            with pytest.raises(psycopg.errors.RaiseException, match='FORBIDDEN'):
                conn.execute(statement, args)


def test_openapi_exposes_administrative_maintenance_schemas(workspace):
    doc = workspace.client.get('/openapi.json').json()
    for path, methods in (('/maintenance', ('get', 'post')), ('/maintenance/{id}', ('get',)),
                          ('/maintenance/{id}/close', ('post',))):
        for method in methods:
            operation = doc['paths'][path][method]
            assert operation['security'] == [{'BearerAuth': []}]
            if method == 'post':
                header = next(p for p in operation['parameters'] if p['in'] == 'header')
                assert header['name'] == 'Idempotency-Key' and header['required'] and header['schema']['format'] == 'uuid'
    assert doc['components']['schemas']['MaintenanceOpened']['examples']
    assert doc['components']['schemas']['MaintenanceClosed']['examples']
