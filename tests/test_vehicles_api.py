"""TB11: fleet CRUD, atomic auto-maintenance and history under real row locks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from scripts.manage_db import prepare_database
from test_administration import deployment, workspace
from test_catalog_api import create as catalog_create
from test_finish_api import finish, state
from test_maintenance_api import card as job_card, close_job
from test_rentals_api import approve, db, start
from test_verifications import wait_for_lock


def vehicle_data(model_id=1, **changes):
    return {'model_id': model_id, 'license_plate_number': 'TB11-'+uuid4().hex[:8].upper(),
            'vin': 'X'+uuid4().hex[:16].upper(), 'manufacture_year': 2024,
            'fuel_type': 'petrol', 'fuel_level': 15, 'kilometrage': 100,
            'commissioned_at': '2026-01-01T10:00:00+03:00', **changes}


def create_vehicle(ws, **changes):
    result = ws.client.post('/admin/vehicles', headers=ws.headers, json=vehicle_data(**{'model_id': ws.model, **changes}))
    assert result.status_code == 201, result.text
    return result.json()


def patch(ws, vehicle_id, **changes):
    return ws.client.patch(f'/admin/vehicles/{vehicle_id}', headers=ws.headers, json=changes)


@pytest.fixture
def garage(workspace):
    ws = workspace
    approve(ws)
    brand = catalog_create(ws, 'brands', name='TB11')
    model = catalog_create(ws, 'models', brand_id=brand['id'], name='Car', category='B')
    ws.brand, ws.model = brand['id'], model['id']
    # Tariff CRUD is TB12; these are preexisting offers, not manual vehicle setup.
    ws.tariffs = [db(ws, "INSERT INTO tariffs(name,billing_mode,unit_rate) VALUES ('Tariff','km',10) RETURNING id")[0][0]]
    return ws


def test_new_vehicle_enters_catalog_starts_and_returns_through_http(garage):
    ws = garage
    car = create_vehicle(ws, license_plate_number='  abc123  ', vin='  xta12345678901234  ')
    ws.vehicles = [car['id']]
    assert car['license_plate_number'] == 'ABC123' and car['vin'] == 'XTA12345678901234'
    assert car['status'] == 'available' and car['fuel_level'] == 15
    assert ws.client.get(f'/admin/vehicles/{car["id"]}', headers=ws.headers).json() == car
    page = ws.client.get('/vehicles/available', headers=ws.client_headers).json()
    assert page['total'] == 1 and page['items'][0]['id'] == car['id']
    assert db(ws, 'SELECT count(*) FROM maintenance') == [(0,)]
    trip = start(ws)
    assert trip.status_code == 201, trip.text
    response = finish(ws, trip.json()['rental_id'])
    assert response.status_code == 200 and response.json()['price'] == '100.00'
    assert response.json()['vehicle_status'] == 'available'
    saved = ws.client.get(f'/admin/vehicles/{car["id"]}', headers=ws.headers).json()
    assert saved['kilometrage'] == 110 and saved['fuel_level'] == 15
    audit = db(ws, "SELECT action,actor_id FROM audit_log WHERE entity='vehicles' ORDER BY id")
    assert audit == [('INSERT', ws.admin_id), ('UPDATE', ws.regular_id), ('UPDATE', ws.regular_id)]


@pytest.mark.parametrize('fuel', [0, 14])
def test_low_fuel_vehicle_has_one_job_until_refuel_and_close(garage, fuel):
    ws = garage
    car = create_vehicle(ws, fuel_level=fuel)
    ws.vehicles = [car['id']]
    assert car['status'] == 'maintenance'
    assert ws.client.get('/vehicles/available', headers=ws.client_headers).json()['total'] == 0
    jobs = ws.client.get('/maintenance?state=open&origin=auto_low_fuel', headers=ws.headers).json()
    assert jobs['total'] == 1 and jobs['items'][0]['vehicle_id'] == car['id']
    job = jobs['items'][0]
    assert job['source_rental_id'] is None and job['opened_by'] is None and job['reason'] == 'low_fuel'
    assert job['opened_at'] == car['commissioned_at']
    assert start(ws).json()['code'] == 'VEHICLE_UNAVAILABLE'
    before = state(ws)
    assert close_job(ws, job['id'], end_fuel=14).json()['code'] == 'FUEL_TOO_LOW'
    assert state(ws) == before
    result = close_job(ws, job['id'], end_fuel=15)
    assert result.status_code == 200 and result.json()['vehicle_status'] == 'available'
    assert job_card(ws, job['id'])['closed_by'] == ws.admin_id
    available = ws.client.get('/vehicles/available', headers=ws.client_headers).json()
    assert available['total'] == 1 and available['items'][0]['fuel_level'] == 15
    assert start(ws).status_code == 201
    assert db(ws, 'SELECT count(*) FROM maintenance') == [(1,)]


def test_unused_vehicle_full_crud_and_audit(garage):
    ws = garage
    model = catalog_create(ws, 'models', brand_id=ws.brand, name='New', category='C')
    car = create_vehicle(ws, fuel_level=100)
    response = patch(ws, car['id'], model_id=model['id'], license_plate_number='  updated  ',
                     vin='  wba12345678901234  ', manufacture_year=2023, fuel_type=' electric ')
    assert response.status_code == 200, response.text
    changed = response.json()
    assert changed == {**car, 'model_id': model['id'], 'license_plate_number': 'UPDATED',
                      'vin': 'WBA12345678901234', 'manufacture_year': 2023, 'fuel_type': 'electric'}
    assert db(ws, 'SELECT model_id,vin FROM vehicles WHERE id=%s', (car['id'],)) == [(model['id'], changed['vin'])]
    assert ws.client.get('/admin/vehicles', headers=ws.headers).json() == {
        'items': [changed], 'limit': 20, 'offset': 0, 'total': 1}
    result = ws.client.delete(f'/admin/vehicles/{car["id"]}', headers=ws.headers)
    assert result.status_code == 204 and result.content == b''
    assert ws.client.get(f'/admin/vehicles/{car["id"]}', headers=ws.headers).status_code == 404
    assert ws.client.delete(f'/admin/vehicles/{car["id"]}', headers=ws.headers).status_code == 404
    audit = db(ws, "SELECT action,actor_id,old_row,new_row FROM audit_log WHERE entity='vehicles' ORDER BY id")
    assert [row[:2] for row in audit] == [('INSERT', ws.admin_id), ('UPDATE', ws.admin_id), ('DELETE', ws.admin_id)]
    assert audit[-1][2]['model_id'] == model['id'] and audit[-1][3] is None


def test_filters_all_sorts_and_second_page(garage):
    ws = garage
    other_brand = catalog_create(ws, 'brands', name='Other')
    other_model = catalog_create(ws, 'models', brand_id=other_brand['id'], name='Other', category='B')
    cars = [create_vehicle(ws, license_plate_number='C', fuel_level=50),
            create_vehicle(ws, license_plate_number='A', fuel_level=50),
            create_vehicle(ws, model_id=other_model['id'], license_plate_number='B', fuel_level=14, fuel_type='diesel')]
    ws.vehicles = [cars[0]['id']]
    assert start(ws).status_code == 201
    for sort in ('id', '-id', 'license_plate_number', '-license_plate_number',
                 'kilometrage', '-kilometrage', 'fuel_level', '-fuel_level'):
        full = ws.client.get('/admin/vehicles', params={'sort': sort}, headers=ws.headers).json()
        pages = [ws.client.get('/admin/vehicles', params={'sort': sort, 'limit': 1, 'offset': i},
                               headers=ws.headers).json() for i in range(3)]
        assert [page['items'][0] for page in pages] == full['items']
        assert all(page['total'] == 3 for page in pages)
    assert [car['id'] for car in ws.client.get('/admin/vehicles?sort=-kilometrage', headers=ws.headers).json()['items']] == [car['id'] for car in cars]
    for params, expected in [({'brand_id': ws.brand}, 2), ({'model_id': other_model['id']}, 1),
        ({'status': 'rented'}, 1), ({'status': 'available'}, 1), ({'status': 'maintenance', 'fuel_type': 'diesel'}, 1),
        ({'brand_id': ws.brand, 'model_id': other_model['id']}, 0), ({'fuel_type': 'unknown'}, 0),
        ({'brand_id': 2**63-1}, 0)]:
        response = ws.client.get('/admin/vehicles', params=params, headers=ws.headers)
        assert response.status_code == 200 and response.json()['total'] == expected
    assert ws.client.get('/admin/vehicles?offset=99', headers=ws.headers).json() == {
        'items': [], 'limit': 20, 'offset': 99, 'total': 3}


def test_duplicate_plate_vin_and_missing_model_do_not_change_rows(garage):
    ws = garage
    car = create_vehicle(ws, license_plate_number='PLATE', vin='XTA12345678901234')
    other = create_vehicle(ws)
    before = state(ws)
    for field in ('license_plate_number', 'vin'):
        value = '  '+car[field].lower()+'  '
        response = ws.client.post('/admin/vehicles', headers=ws.headers, json=vehicle_data(ws.model, **{field: value}))
        assert response.status_code == 409 and response.json() == {'code': 'RESOURCE_EXISTS', 'field': field}
        response = patch(ws, other['id'], **{field: value})
        assert response.status_code == 409 and response.json()['code'] == 'RESOURCE_EXISTS'
    for method, path, body in [('post', '/admin/vehicles', vehicle_data(2**63-1)),
                               ('patch', f'/admin/vehicles/{other["id"]}', {'model_id': 2**63-1})]:
        response = ws.client.request(method, path, headers=ws.headers, json=body)
        assert response.status_code == 422 and response.json() == {'code': 'INVALID_REFERENCE', 'field': 'model_id'}
    assert state(ws) == before


@pytest.mark.parametrize('used_by', ['active', 'completed', 'open_job', 'closed_job'])
def test_history_blocks_model_change_and_deletion(garage, used_by):
    ws = garage
    car = create_vehicle(ws, fuel_level=14 if 'job' in used_by else 15)
    ws.vehicles = [car['id']]
    other = catalog_create(ws, 'models', brand_id=ws.brand, name='Other', category='B')
    if 'job' in used_by:
        job_id = ws.client.get('/maintenance', headers=ws.headers).json()['items'][0]['id']
        if used_by == 'closed_job':
            assert close_job(ws, job_id).status_code == 200
        # Maintenance does not count as a trip: model changes are allowed.
        assert patch(ws, car['id'], model_id=other['id']).status_code == 200
    else:
        trip = start(ws).json()
        if used_by == 'completed':
            assert finish(ws, trip['rental_id']).status_code == 200
        before = state(ws)
        response = patch(ws, car['id'], model_id=other['id'], license_plate_number='ROLLBACK')
        assert response.status_code == 409 and response.json() == {'code': 'HISTORY_CONFLICT', 'field': 'model_id'}
        assert state(ws) == before
        assert patch(ws, car['id'], model_id=ws.model, license_plate_number='PERMITTED').status_code == 200
    before = state(ws)
    response = ws.client.delete(f'/admin/vehicles/{car["id"]}', headers=ws.headers)
    assert response.status_code == 409 and response.json() == {'code': 'RESOURCE_IN_USE'}
    assert state(ws) == before


@pytest.mark.parametrize('field,value', [
    ('model_id', True), ('model_id', 1.0), ('model_id', '1'), ('model_id', 0), ('model_id', 2**63),
    ('license_plate_number', ''), ('license_plate_number', '  '), ('license_plate_number', 'X\x00Y'),
    ('vin', 'X'*16), ('vin', 'X'*18), ('vin', 'I'*17), ('vin', 'O'*17), ('vin', 'Q'*17),
    ('manufacture_year', True), ('manufacture_year', 2024.0), ('manufacture_year', '2024'),
    ('manufacture_year', 1885), ('manufacture_year', 32768), ('manufacture_year', 2027),
    ('fuel_type', ''), ('fuel_type', '  '), ('fuel_type', 'p\x00trol'),
    ('fuel_level', -1), ('fuel_level', 101), ('fuel_level', True), ('fuel_level', 15.0),
    ('kilometrage', -1), ('kilometrage', 2**31), ('kilometrage', '100'),
    ('commissioned_at', '2026-01-01T12:00:00'), ('commissioned_at', '2026-01-01'),
    ('commissioned_at', 1), ('commissioned_at', 'infinity'),
    ('commissioned_at', '0001-01-01T00:00:00+14:00'), ('commissioned_at', '9999-12-31T23:59:59-12:00'),
    ('status', 'available'), ('id', 1), ('actor_id', 1),
])
def test_invalid_create_input(workspace, field, value):
    ws = workspace
    before = state(ws)
    response = ws.client.post('/admin/vehicles', headers=ws.headers, json=vehicle_data(**{field: value}))
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'
    assert state(ws) == before


def test_create_requires_all_fields_and_patch_forbids_null_or_unlisted_fields(workspace):
    ws = workspace
    data = vehicle_data()
    for field in data:
        for value in (None, 'missing'):
            body = {key: val for key, val in data.items() if key != field}
            if value is None:
                body[field] = None
            response = ws.client.post('/admin/vehicles', headers=ws.headers, json=body)
            assert response.status_code == 422, (field, response.text)
    for body in ({}, {'model_id': None}, {'license_plate_number': None}, {'vin': None},
                 {'manufacture_year': None}, {'fuel_type': None}, {'status': 'available'},
                 {'fuel_level': 100}, {'kilometrage': 100}, {'commissioned_at': data['commissioned_at']},
                 {'id': 1}, {'actor_id': 1}, {'model_id': True}, {'vin': 'BAD'}):
        result = patch(ws, 1, **body)
        assert result.status_code == 422 and result.json()['code'] == 'VALIDATION_ERROR'
    assert state(ws) == [(None, None, None, None, None, None)]


@pytest.mark.parametrize('query', ['?sort=model_id', '?sort=id;DROP TABLE users', '?status=unknown',
    '?name=car', '?brand_id=true', '?model_id=1.0', '?brand_id=9223372036854775808',
    '?limit=0', '?limit=101', '?offset=-1', '?offset=1.0', '?fuel_type=%00', '?actor_id=1',
    '/0', '/true', '/1.0', '/9223372036854775808', '/1?extra=1'])
def test_invalid_query_and_ids(workspace, query):
    result = workspace.client.get('/admin/vehicles'+query, headers=workspace.headers)
    assert result.status_code == 422 and result.json()['code'] == 'VALIDATION_ERROR'


def test_all_routes_check_authentication_and_fresh_role_and_missing_objects(garage):
    ws = garage
    car = create_vehicle(ws)
    path = f'/admin/vehicles/{car["id"]}'
    calls = [('get', '/admin/vehicles', None), ('post', '/admin/vehicles', vehicle_data(ws.model)),
             ('get', path, None), ('patch', path, {'fuel_type': 'diesel'}), ('delete', path, None)]
    before = state(ws)
    for method, route, body in calls:
        for headers, status in (({}, 401), (ws.client_headers, 403)):
            result = ws.client.request(method, route, headers=headers, **({'json': body} if body else {}))
            assert result.status_code == status
    for method in ('get', 'patch', 'delete'):
        result = ws.client.request(method, f'/admin/vehicles/{2**63-1}', headers=ws.headers,
                                   **({'json': {'fuel_type': 'diesel'}} if method == 'patch' else {}))
        assert result.status_code == 404 and result.json()['code'] == 'NOT_FOUND'
    assert state(ws) == before
    assert patch(ws, car['id'], manufacture_year=2027).status_code == 422
    db(ws, "UPDATE users SET role='client',verification_status='pending' WHERE id=%s", (ws.admin_id,))
    assert ws.client.get('/admin/vehicles', headers=ws.headers).status_code == 403


@pytest.mark.parametrize('first', ['start', 'patch'])
def test_model_change_and_first_start_serialize_on_vehicle(garage, first):
    ws = garage
    car = create_vehicle(ws)
    ws.vehicles = [car['id']]
    other = catalog_create(ws, 'models', brand_id=ws.brand, name='Category C', category='C')
    calls = {'start': lambda: start(ws), 'patch': lambda: patch(ws, car['id'], model_id=other['id'])}
    functions = {'start': 'start_rental', 'patch': 'patch_vehicle'}
    second = 'patch' if first == 'start' else 'start'
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.vehicles WHERE id=%s FOR UPDATE').format(sql.Identifier(ws.settings.schema)), (car['id'],))
        try:
            winning = pool.submit(calls[first])
            wait_for_lock(ws.settings, functions[first])
            waiting = pool.submit(calls[second])
            wait_for_lock(ws.settings, functions[second])
        finally:
            blocker.commit()
        assert winning.result(timeout=10).status_code == (201 if first == 'start' else 200)
        result = waiting.result(timeout=10)
    assert result.status_code == (409 if first == 'start' else 403), result.text
    assert result.json()['code'] == ('HISTORY_CONFLICT' if first == 'start' else 'DRIVER_NOT_ELIGIBLE')
    assert db(ws, 'SELECT model_id FROM vehicles WHERE id=%s', (car['id'],)) == [(ws.model if first == 'start' else other['id'],)]
    assert db(ws, 'SELECT count(*) FROM rentals') == [(1 if first == 'start' else 0,)]


@pytest.mark.parametrize('first', ['start', 'delete'])
def test_delete_and_first_start_share_vehicle_lock(garage, first):
    ws = garage
    car = create_vehicle(ws)
    ws.vehicles = [car['id']]
    calls = {'start': lambda: start(ws), 'delete': lambda: ws.client.delete(f'/admin/vehicles/{car["id"]}', headers=ws.headers)}
    functions = {'start': 'start_rental', 'delete': 'delete_vehicle'}
    second = 'delete' if first == 'start' else 'start'
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.vehicles WHERE id=%s FOR UPDATE').format(sql.Identifier(ws.settings.schema)), (car['id'],))
        try:
            winning = pool.submit(calls[first])
            wait_for_lock(ws.settings, functions[first])
            waiting = pool.submit(calls[second])
            wait_for_lock(ws.settings, functions[second])
        finally:
            blocker.commit()
        assert winning.result(timeout=10).status_code == (201 if first == 'start' else 204)
        result = waiting.result(timeout=10)
    assert result.status_code == (409 if first == 'start' else 404), result.text
    assert result.json()['code'] == ('RESOURCE_IN_USE' if first == 'start' else 'NOT_FOUND')


@pytest.mark.parametrize('field', ['license_plate_number', 'vin'])
def test_concurrent_duplicate_creations_only_create_one_vehicle(garage, field):
    ws = garage
    shared = vehicle_data(ws.model)[field]
    barrier = Barrier(2)
    def attempt(i):
        body = vehicle_data(ws.model, **{field: shared.lower() if i else shared})
        barrier.wait(timeout=10)
        return ws.client.post('/admin/vehicles', headers=ws.headers, json=body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert sorted(result.status_code for result in results) == [201, 409]
    assert next(result for result in results if result.status_code == 409).json()['code'] == 'RESOURCE_EXISTS'
    assert db(ws, 'SELECT count(*) FROM vehicles') == [(1,)]


@pytest.mark.parametrize('sqlstate,failures,status', [('XX000', 1, 500), ('23505', 1, 500),
    ('40001', 1, 201), ('40P01', 2, 201), ('40001', 3, 503), ('40P01', 3, 503)])
def test_failure_after_job_insert_rolls_back_vehicle_job_audit_and_retries(garage, sqlstate, failures, status, monkeypatch):
    ws = garage
    db(ws, 'CREATE SEQUENCE vehicle_attempts')
    db(ws, sql.SQL('''CREATE FUNCTION fail_created_job() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN IF nextval({sequence}) <= {failures} THEN
            RAISE EXCEPTION USING ERRCODE={state}, MESSAGE='private vehicle failure';
        END IF; RETURN NEW; END; $$;
        CREATE TRIGGER fail_created_job AFTER INSERT ON maintenance FOR EACH ROW EXECUTE FUNCTION fail_created_job();''').format(
        sequence=sql.Literal(ws.settings.schema+'.vehicle_attempts'), failures=sql.Literal(failures), state=sql.Literal(sqlstate)))
    before = state(ws)
    connect = psycopg.connect
    connections = []
    def tracked_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        if kwargs.get('user') == ws.settings.user:
            connections.append(conn)
        return conn
    monkeypatch.setattr(psycopg, 'connect', tracked_connect)
    body = vehicle_data(ws.model, fuel_level=14)
    result = ws.client.post('/admin/vehicles', headers=ws.headers, json=body)
    assert result.status_code == status, result.text
    assert all(conn.closed for conn in connections)
    attempts = min(failures+1, 3) if sqlstate in ('40001', '40P01') else 1
    assert db(ws, 'SELECT last_value FROM vehicle_attempts') == [(attempts,)]
    if status != 201:
        assert result.json() == {'code': 'TEMPORARILY_UNAVAILABLE' if status == 503 else 'INTERNAL_ERROR'}
        assert state(ws) == before
        db(ws, 'DROP TRIGGER fail_created_job ON maintenance')
        assert ws.client.post('/admin/vehicles', headers=ws.headers, json=body).status_code == 201
    assert db(ws, 'SELECT count(*) FROM vehicles') == [(1,)]
    assert db(ws, 'SELECT count(*) FROM maintenance') == [(1,)]
    assert db(ws, "SELECT count(*) FROM audit_log WHERE entity='vehicles'") == [(1,)]


@pytest.mark.parametrize('operation', ['create', 'patch', 'delete'])
def test_audit_error_rolls_back_entire_fleet_operation(garage, operation):
    ws = garage
    car = create_vehicle(ws)
    db(ws, '''CREATE FUNCTION fail_vehicle_audit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF NEW.entity='vehicles' THEN RAISE EXCEPTION USING ERRCODE='XX000', MESSAGE='private audit failure'; END IF;
        RETURN NEW; END; $$;
        CREATE TRIGGER fail_vehicle_audit AFTER INSERT ON audit_log FOR EACH ROW EXECUTE FUNCTION fail_vehicle_audit();''')
    before = state(ws)
    calls = {'create': lambda: ws.client.post('/admin/vehicles', headers=ws.headers, json=vehicle_data(ws.model, fuel_level=14)),
             'patch': lambda: patch(ws, car['id'], fuel_type='diesel'),
             'delete': lambda: ws.client.delete(f'/admin/vehicles/{car["id"]}', headers=ws.headers)}
    result = calls[operation]()
    assert result.status_code == 500 and result.json() == {'code': 'INTERNAL_ERROR'}
    assert state(ws) == before


@pytest.mark.parametrize('operation', ['patch', 'delete'])
def test_role_is_rechecked_after_waiting_for_vehicle(garage, operation):
    ws = garage
    car = create_vehicle(ws)
    before = state(ws)
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.vehicles WHERE id=%s FOR UPDATE').format(sql.Identifier(ws.settings.schema)), (car['id'],))
        try:
            pending = pool.submit(ws.client.request, operation, f'/admin/vehicles/{car["id"]}', headers=ws.headers,
                                  **({'json': {'fuel_type': 'diesel'}} if operation == 'patch' else {}))
            wait_for_lock(ws.settings, operation+'_vehicle')
            blocker.execute(sql.SQL("UPDATE {}.users SET role='client',verification_status='pending' WHERE id=%s").format(
                sql.Identifier(ws.settings.schema)), (ws.admin_id,))
        finally:
            blocker.commit()
        result = pending.result(timeout=10)
    assert result.status_code == 403 and result.json() == {'code': 'FORBIDDEN'}
    assert state(ws) == before


def test_migrations_acl_direct_sql_and_temporary_schema_defense(garage):
    ws = garage
    car = create_vehicle(ws)
    before = state(ws)
    for _ in range(2):
        prepare_database(ws.settings.schema, ws.settings.password)
    assert state(ws) == before
    assert ws.client.get('/admin/vehicles', headers=ws.headers).json()['total'] == 1
    assert patch(ws, car['id'], fuel_type='diesel').status_code == 200
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        for statement in ('SELECT * FROM vehicles', 'UPDATE vehicles SET fuel_level=100',
                          'DELETE FROM vehicles', 'INSERT INTO maintenance DEFAULT VALUES', 'DELETE FROM audit_log'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
        names = ['create_vehicle', 'patch_vehicle', 'delete_vehicle', 'get_vehicle_card', 'list_vehicles']
        metadata = conn.execute('''SELECT has_function_privilege('public',p.oid,'EXECUTE'),p.prosecdef,p.proconfig
            FROM pg_proc p WHERE p.pronamespace=%s::regnamespace AND p.proname=ANY(%s)''', (ws.settings.schema, names)).fetchall()
        assert len(metadata) == 5 and all(not public and definer and 'pg_temp' in config[0] for public, definer, config in metadata)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)')
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')", (ws.regular_id,))
        conn.execute('SET search_path=pg_temp,public')
        args = (ws.regular_id, ws.model, 'PLATE', 'XTA12345678901234', 2024, 'petrol', 15, 100,
                datetime.fromisoformat('2026-01-01T10:00:00+03:00'))
        calls = [('create_vehicle', args, 'FORBIDDEN'), ('patch_vehicle', (ws.regular_id, car['id'], None, None, None, None, 'petrol'), 'FORBIDDEN'),
                 ('delete_vehicle', (ws.regular_id, car['id']), 'FORBIDDEN'), ('get_vehicle_card', (ws.regular_id, car['id']), 'FORBIDDEN'),
                 ('list_vehicles', (ws.regular_id, None, None, None, None, 20, 0, 'id'), 'FORBIDDEN'),
                 ('create_vehicle', (ws.admin_id, *args[1:6], -1, *args[7:]), 'INVALID_RESOURCE'),
                 ('patch_vehicle', (ws.admin_id, car['id'], None, None, None, None, None), 'INVALID_RESOURCE'),
                 ('patch_vehicle', (ws.admin_id, car['id'], None, None, None, 1885, None), 'INVALID_RESOURCE'),
                 ('list_vehicles', (ws.admin_id, None, None, 'bad', None, 20, 0, 'id'), 'INVALID_QUERY'),
                 ('list_vehicles', (ws.admin_id, None, None, None, None, 101, 0, 'id'), 'INVALID_QUERY'),
                 ('list_vehicles', (ws.admin_id, None, None, None, None, 20, -1, 'id'), 'INVALID_QUERY'),
                 ('list_vehicles', (ws.admin_id, None, None, None, None, 20, 0, 'vin'), 'INVALID_QUERY')]
        for name, parameters, code in calls:
            statement = sql.SQL('SELECT * FROM {}.{}({})').format(sql.Identifier(ws.settings.schema), sql.Identifier(name),
                sql.SQL(',').join(sql.Placeholder() for _ in parameters))
            with pytest.raises(psycopg.errors.RaiseException, match=code):
                conn.execute(statement, parameters)


def test_openapi_documents_fleet_contract(workspace):
    doc = workspace.client.get('/openapi.json').json()
    for path, methods in (('/admin/vehicles', ('get', 'post')), ('/admin/vehicles/{id}', ('get', 'patch', 'delete'))):
        for method in methods:
            op = doc['paths'][path][method]
            assert op['security'] == [{'BearerAuth': []}]
            assert {'401', '403', '422', '500', '503'} <= set(op['responses'])
    assert 'content' not in doc['paths']['/admin/vehicles/{id}']['delete']['responses']['204']
    schemas = doc['components']['schemas']
    assert schemas['VehicleRequest']['additionalProperties'] is False
    assert set(schemas['VehicleRequest']['required']) == set(vehicle_data())
    assert set(schemas['VehiclePatch']['properties']) == {'model_id', 'license_plate_number', 'vin', 'manufacture_year', 'fuel_type'}
    assert schemas['VehicleCard']['examples']
