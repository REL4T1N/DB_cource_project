"""TB10: real HTTP CRUD, restricted SQL, history protection and first-trip races."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
from psycopg import sql
import pytest

from scripts.manage_db import prepare_database
from test_administration import deployment, workspace
from test_finish_api import finish
from test_rentals_api import db, fleet, start
from test_verifications import wait_for_lock


def create(ws, collection, **body):
    response = ws.client.post(f'/admin/{collection}', headers=ws.headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def patch(ws, collection, entry_id, **body):
    return ws.client.patch(f'/admin/{collection}/{entry_id}', headers=ws.headers, json=body)


def snapshot(ws):
    return db(ws, '''SELECT (SELECT jsonb_agg(to_jsonb(b) ORDER BY id) FROM brands b),
        (SELECT jsonb_agg(to_jsonb(m) ORDER BY id) FROM models m),
        (SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM rentals r),
        (SELECT jsonb_agg(to_jsonb(a) ORDER BY id) FROM audit_log a)''')


def test_full_crud_and_committed_results(workspace):
    ws = workspace
    brand = create(ws, 'brands', name='  Lada  ')
    assert brand['name'] == 'Lada'
    model = create(ws, 'models', brand_id=brand['id'], name='  Vesta  ', category='B')
    assert model == {'id': model['id'], 'brand_id': brand['id'], 'name': 'Vesta', 'category': 'B'}
    for collection, card in (('brands', brand), ('models', model)):
        assert ws.client.get(f'/admin/{collection}/{card["id"]}', headers=ws.headers).json() == card
        assert ws.client.get(f'/admin/{collection}', headers=ws.headers).json() == {
            'items': [card], 'total': 1, 'limit': 20, 'offset': 0}
    other = create(ws, 'brands', name='Other')
    assert patch(ws, 'brands', brand['id'], name='Renamed').json()['name'] == 'Renamed'
    changed = patch(ws, 'models', model['id'], name='New', brand_id=other['id'], category='C1')
    assert changed.status_code == 200 and changed.json()['category'] == 'C1'
    assert db(ws, 'SELECT brand_id,name,category FROM models WHERE id=%s', (model['id'],)) == [(other['id'], 'New', 'C1')]
    for collection, card in (('models', model), ('brands', brand), ('brands', other)):
        result = ws.client.delete(f'/admin/{collection}/{card["id"]}', headers=ws.headers)
        assert result.status_code == 204 and result.content == b''
        assert ws.client.get(f'/admin/{collection}/{card["id"]}', headers=ws.headers).status_code == 404
        assert ws.client.delete(f'/admin/{collection}/{card["id"]}', headers=ws.headers).status_code == 404


def test_duplicates_references_and_restrict_deletion(fleet):
    ws = fleet
    other = create(ws, 'brands', name='Other')
    other_model = create(ws, 'models', brand_id=other['id'], name='Model', category='B')
    before = snapshot(ws)
    for collection, body in [('brands', {'name': '  tb05 '}),
        ('models', {'brand_id': ws.brand, 'name': ' model ', 'category': 'C'})]:
        response = ws.client.post(f'/admin/{collection}', headers=ws.headers, json=body)
        assert response.status_code == 409 and response.json()['code'] == 'RESOURCE_EXISTS'
    assert patch(ws, 'brands', other['id'], name='tb05').json()['code'] == 'RESOURCE_EXISTS'
    assert patch(ws, 'models', other_model['id'], brand_id=ws.brand).json()['code'] == 'RESOURCE_EXISTS'
    for method, path, body in [('post', '/admin/models', {'brand_id': 2**63-1, 'name': 'X', 'category': 'B'}),
        ('patch', f'/admin/models/{ws.model}', {'brand_id': 2**63-1})]:
        response = ws.client.request(method, path, headers=ws.headers, json=body)
        assert response.status_code == 422 and response.json() == {'code': 'INVALID_REFERENCE', 'field': 'brand_id'}
    for collection, entry_id in [('brands', ws.brand), ('models', ws.model)]:
        response = ws.client.delete(f'/admin/{collection}/{entry_id}', headers=ws.headers)
        assert response.status_code == 409 and response.json()['code'] == 'RESOURCE_IN_USE'
    assert snapshot(ws) == before


@pytest.mark.parametrize('completed', [False, True])
def test_history_protects_grouping_but_allows_names_and_unchanged_values(fleet, completed):
    ws = fleet
    trip = start(ws).json()
    if completed:
        assert finish(ws, trip['rental_id']).status_code == 200
    other = create(ws, 'brands', name='Other')
    before = snapshot(ws)
    for body in ({'brand_id': other['id']}, {'category': 'C'}, {'name': 'Must roll back', 'category': 'C'}):
        result = patch(ws, 'models', ws.model, **body)
        assert result.status_code == 409 and result.json() == {'code': 'HISTORY_CONFLICT'}
        assert snapshot(ws) == before
    assert patch(ws, 'models', ws.model, brand_id=ws.brand, category='B', name='Renamed').status_code == 200
    assert patch(ws, 'brands', ws.brand, name='Renamed brand').status_code == 200
    assert db(ws, 'SELECT brand_id,category FROM models WHERE id=%s', (ws.model,)) == [(ws.brand, 'B')]
    history = ws.client.get(f'/rentals/{trip["rental_id"]}', headers=ws.client_headers)
    assert history.status_code == 200 and history.json()['vehicle_id'] == ws.vehicles[0]


def test_filters_literal_substrings_sorting_and_second_page(workspace):
    ws = workspace
    brands = [create(ws, 'brands', name=name) for name in ('Alpha', 'BETA', '100%_Real')]
    for i, brand in enumerate(brands):
        create(ws, 'models', brand_id=brand['id'], name='Shared', category='B' if i < 2 else 'C')
    create(ws, 'models', brand_id=brands[0]['id'], name='Other', category='C')
    for collection in ('brands', 'models'):
        for sort in ('id', '-id', 'name', '-name'):
            entire = ws.client.get(f'/admin/{collection}', params={'sort': sort}, headers=ws.headers).json()
            pages = [ws.client.get(f'/admin/{collection}', params={'sort': sort, 'limit': 1, 'offset': i},
                                   headers=ws.headers).json() for i in range(entire['total'])]
            assert [page['items'][0] for page in pages] == entire['items']
            assert all(page['total'] == entire['total'] for page in pages)
            assert ws.client.get(f'/admin/{collection}?offset=999', headers=ws.headers).json()['total'] == entire['total']
    for name in ('%', '_', 'real'):
        assert ws.client.get('/admin/brands', params={'name': name}, headers=ws.headers).json()['items'] == [brands[-1]]
    query = {'brand_id': brands[0]['id'], 'category': 'B', 'name': 'HAr', 'limit': 1}
    page = ws.client.get('/admin/models', params=query, headers=ws.headers).json()
    assert page['total'] == 1 and page['items'][0]['name'] == 'Shared'
    assert ws.client.get('/admin/models?name=Shared&category=B&offset=2', headers=ws.headers).json() == {
        'items': [], 'limit': 20, 'offset': 2, 'total': 2}
    assert ws.client.get('/admin/brands?name=absent', headers=ws.headers).json()['items'] == []


@pytest.mark.parametrize('collection', ['brands', 'models'])
def test_every_route_checks_authentication_and_current_role(workspace, collection):
    ws = workspace
    brand = create(ws, 'brands', name='Brand')
    body = {'name': 'New'} if collection == 'brands' else {'name': 'New', 'brand_id': brand['id'], 'category': 'B'}
    card = create(ws, collection, **body)
    base = f'/admin/{collection}'
    calls = [('get', base, None), ('post', base, body), ('get', f'{base}/{card["id"]}', None),
             ('patch', f'{base}/{card["id"]}', {'name': 'Changed'}), ('delete', f'{base}/{card["id"]}', None)]
    before = snapshot(ws)
    for method, path, data in calls:
        for headers, status in (({}, 401), (ws.client_headers, 403)):
            response = ws.client.request(method, path, headers=headers, **({'json': data} if data else {}))
            assert response.status_code == status, response.text
    assert snapshot(ws) == before
    db(ws, "UPDATE users SET role='client',verification_status='pending' WHERE id=%s", (ws.admin_id,))
    assert ws.client.get(base, headers=ws.headers).status_code == 403


@pytest.mark.parametrize('collection,body', [
    ('brands', {}), ('brands', {'name': ''}), ('brands', {'name': '   '}), ('brands', {'name': None}),
    ('brands', {'name': 1}), ('brands', {'name': 'x\x00y'}), ('brands', {'name': 'X', 'id': 1}),
    ('models', {}), ('models', {'brand_id': None}), ('models', {'category': None}),
    ('models', {'name': None}), ('models', {'brand_id': True}), ('models', {'brand_id': 1.0}),
    ('models', {'brand_id': '1'}), ('models', {'brand_id': 0}), ('models', {'brand_id': 2**63}),
    ('models', {'name': ''}), ('models', {'name': 'x\x00y'}), ('models', {'category': 'b'}),
    ('models', {'category': 'B\n'}), ('models', {'category': 'B-1'}), ('models', {'role': 'admin'}),
])
def test_invalid_patch_is_rejected_without_writes(workspace, collection, body):
    ws = workspace
    before = snapshot(ws)
    result = patch(ws, collection, 1, **body)
    assert result.status_code == 422 and result.json()['code'] == 'VALIDATION_ERROR'
    assert snapshot(ws) == before


@pytest.mark.parametrize('path', [
    '/brands?brand_id=1', '/brands?sort=category', '/models?sort=name;DROP TABLE users',
    '/models?category=b', '/models?category=B%0A', '/models?brand_id=true', '/models?brand_id=1.0',
    '/models?brand_id=9223372036854775808', '/brands?limit=0', '/brands?limit=101',
    '/brands?offset=-1', '/brands?offset=1.0', '/brands?name=%00', '/brands?actor_id=1',
    '/models/0', '/models/true', '/models/1.0', '/models/9223372036854775808', '/models/1?extra=1',
])
def test_invalid_query_and_ids(workspace, path):
    result = workspace.client.get('/admin'+path, headers=workspace.headers)
    assert result.status_code == 422 and result.json()['code'] == 'VALIDATION_ERROR'


def test_missing_resources_and_required_create_fields(workspace):
    ws = workspace
    for collection in ('brands', 'models'):
        for method in ('get', 'patch', 'delete'):
            result = ws.client.request(method, f'/admin/{collection}/{2**63-1}', headers=ws.headers,
                                       **({'json': {'name': 'X'}} if method == 'patch' else {}))
            assert result.status_code == 404 and result.json() == {'code': 'NOT_FOUND'}
    for body in ({'name': 'X'}, {'brand_id': 1, 'category': 'B'}, {'brand_id': 1, 'name': 'X'}):
        assert ws.client.post('/admin/models', headers=ws.headers, json=body).status_code == 422


@pytest.mark.parametrize('first', ['start', 'edit'])
@pytest.mark.parametrize('field', ['brand_id', 'category'])
def test_first_rental_and_model_change_serialize_on_model(fleet, first, field):
    ws = fleet
    other = create(ws, 'brands', name='Other')
    value = other['id'] if field == 'brand_id' else 'C'
    calls = {'start': lambda: start(ws), 'edit': lambda: patch(ws, 'models', ws.model, **{field: value})}
    functions = {'start': 'start_rental', 'edit': 'save_model'}
    second = 'edit' if first == 'start' else 'start'
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.models WHERE id=%s FOR UPDATE').format(
            sql.Identifier(ws.settings.schema)), (ws.model,))
        try:
            winning = pool.submit(calls[first])
            wait_for_lock(ws.settings, functions[first])
            waiting = pool.submit(calls[second])
            wait_for_lock(ws.settings, functions[second])
        finally:
            blocker.commit()
        assert winning.result(timeout=10).status_code == (201 if first == 'start' else 200)
        response = waiting.result(timeout=10)
    if first == 'start':
        assert response.status_code == 409 and response.json()['code'] == 'HISTORY_CONFLICT'
        assert db(ws, 'SELECT brand_id,category FROM models WHERE id=%s', (ws.model,)) == [(ws.brand, 'B')]
    elif field == 'category':
        assert response.status_code == 403 and response.json()['code'] == 'DRIVER_NOT_ELIGIBLE'
        assert db(ws, 'SELECT count(*) FROM rentals') == [(0,)]
    else:
        assert response.status_code == 201
        assert db(ws, 'SELECT m.brand_id FROM rentals r JOIN vehicles v ON v.id=r.vehicle_id JOIN models m ON m.id=v.model_id') == [(other['id'],)]


@pytest.mark.parametrize('collection', ['brands', 'models'])
def test_concurrent_normalized_duplicates_create_once(workspace, collection):
    ws = workspace
    brand = create(ws, 'brands', name='Parent')
    barrier = Barrier(2)
    def attempt(i):
        barrier.wait(timeout=10)
        body = {'name': '  Same  ' if i else 'same'}
        if collection == 'models':
            body.update(brand_id=brand['id'], category='B')
        return ws.client.post(f'/admin/{collection}', headers=ws.headers, json=body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert sorted(result.status_code for result in results) == [201, 409]
    assert next(result for result in results if result.status_code == 409).json()['code'] == 'RESOURCE_EXISTS'
    assert ws.client.get(f'/admin/{collection}?name=same', headers=ws.headers).json()['total'] == 1


def test_repeat_migrations_restrict_writes_and_secure_function_search_path(fleet):
    ws = fleet
    before = snapshot(ws)
    for _ in range(2):
        prepare_database(ws.settings.schema, ws.settings.password)
    assert snapshot(ws) == before
    assert patch(ws, 'models', ws.model, name='After ACL').status_code == 200
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        for command in ("INSERT INTO brands(name) VALUES ('Forbidden')", "UPDATE models SET category='C'", 'DELETE FROM models'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(command)
        calls = [('save_brand', (ws.regular_id, None, 'X')),
                 ('save_model', (ws.regular_id, ws.model, None, 'X', None)),
                 ('get_catalog_entry', (ws.regular_id, 'models', ws.model)),
                 ('delete_catalog_entry', (ws.regular_id, 'models', ws.model)),
                 ('list_catalog', (ws.regular_id, 'brands', None, None, None, 20, 0, 'id'))]
        privileges = conn.execute('''SELECT p.proname,has_function_privilege('public',p.oid,'EXECUTE'),
            p.prosecdef,p.proconfig FROM pg_proc p WHERE p.pronamespace=%s::regnamespace
            AND p.proname=ANY(%s)''', (ws.settings.schema, [name for name, _ in calls])).fetchall()
        assert len(privileges) == 5
        assert all(not public and definer and 'pg_temp' in config[0] for _, public, definer, config in privileges)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)')
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')", (ws.regular_id,))
        conn.execute('SET search_path=pg_temp,public')
        for name, args in calls:
            statement = sql.SQL('SELECT * FROM {}.{}({})').format(sql.Identifier(ws.settings.schema), sql.Identifier(name),
                sql.SQL(',').join(sql.Placeholder() for _ in args))
            with pytest.raises(psycopg.errors.RaiseException, match='FORBIDDEN'):
                conn.execute(statement, args)
        invalid = [('save_brand', (ws.admin_id, None, '  '), 'INVALID_RESOURCE'),
                   ('save_model', (ws.admin_id, None, ws.brand, 'X', None), 'INVALID_RESOURCE'),
                   ('save_model', (ws.admin_id, ws.model, None, None, None), 'INVALID_RESOURCE'),
                   ('save_model', (ws.admin_id, ws.model, None, None, 'b'), 'INVALID_RESOURCE'),
                   ('get_catalog_entry', (ws.admin_id, 'users', 1), 'INVALID_RESOURCE'),
                   ('delete_catalog_entry', (ws.admin_id, 'users', 1), 'INVALID_RESOURCE'),
                   ('list_catalog', (ws.admin_id, 'users', None, None, None, 20, 0, 'id'), 'INVALID_QUERY'),
                   ('list_catalog', (ws.admin_id, 'brands', None, None, None, 101, 0, 'id'), 'INVALID_QUERY'),
                   ('list_catalog', (ws.admin_id, 'models', None, None, None, 20, -1, 'id'), 'INVALID_QUERY'),
                   ('list_catalog', (ws.admin_id, 'models', None, None, None, 20, 0, 'role'), 'INVALID_QUERY')]
        for name, args, code in invalid:
            statement = sql.SQL('SELECT * FROM {}.{}({})').format(sql.Identifier(ws.settings.schema), sql.Identifier(name),
                sql.SQL(',').join(sql.Placeholder() for _ in args))
            with pytest.raises(psycopg.errors.RaiseException, match=code):
                conn.execute(statement, args)


@pytest.mark.parametrize('collection', ['brands', 'models'])
@pytest.mark.parametrize('action', ['patch', 'delete'])
def test_actor_is_checked_again_after_waiting_for_catalog_row(workspace, collection, action):
    ws = workspace
    brand = create(ws, 'brands', name='Parent')
    card = brand if collection == 'brands' else create(ws, 'models', brand_id=brand['id'], name='Model', category='B')
    before = snapshot(ws)
    function = 'delete_catalog_entry' if action == 'delete' else ('save_brand' if collection == 'brands' else 'save_model')
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.{} WHERE id=%s FOR UPDATE').format(
            sql.Identifier(ws.settings.schema), sql.Identifier(collection)), (card['id'],))
        try:
            pending = pool.submit(ws.client.request, action, f'/admin/{collection}/{card["id"]}',
                headers=ws.headers, **({'json': {'name': 'Changed'}} if action == 'patch' else {}))
            wait_for_lock(ws.settings, function)
            blocker.execute(sql.SQL("UPDATE {}.users SET role='client',verification_status='pending' WHERE id=%s").format(
                sql.Identifier(ws.settings.schema)), (ws.admin_id,))
        finally:
            blocker.commit()
        response = pending.result(timeout=10)
    assert response.status_code == 403 and response.json() == {'code': 'FORBIDDEN'}
    assert snapshot(ws) == before


@pytest.mark.parametrize('sqlstate,failures,status', [('40001', 1, 200), ('40P01', 2, 200),
    ('40001', 3, 503), ('40P01', 3, 503), ('23505', 1, 500), ('XX000', 1, 500)])
def test_technical_failure_rolls_back_model_and_retries_only_aborted_transactions(fleet, sqlstate, failures, status):
    ws = fleet
    db(ws, 'CREATE SEQUENCE catalog_attempts')
    db(ws, sql.SQL('''CREATE FUNCTION fail_model() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN IF nextval({sequence}) <= {failures} THEN
            RAISE EXCEPTION USING ERRCODE={state}, MESSAGE='private catalog failure';
        END IF; RETURN NEW; END; $$;
        CREATE TRIGGER fail_model AFTER UPDATE ON models FOR EACH ROW EXECUTE FUNCTION fail_model();''').format(
        sequence=sql.Literal(ws.settings.schema+'.catalog_attempts'), failures=sql.Literal(failures), state=sql.Literal(sqlstate)))
    before = snapshot(ws)
    response = patch(ws, 'models', ws.model, name='Changed')
    assert response.status_code == status, response.text
    attempts = min(failures+1, 3) if sqlstate in ('40001', '40P01') else 1
    assert db(ws, 'SELECT last_value FROM catalog_attempts') == [(attempts,)]
    if status != 200:
        assert response.json() == {'code': 'TEMPORARILY_UNAVAILABLE' if status == 503 else 'INTERNAL_ERROR'}
        assert snapshot(ws) == before
    db(ws, 'DROP TRIGGER fail_model ON models')
    assert patch(ws, 'models', ws.model, name='Changed').status_code == 200


def test_openapi_documents_catalog_operations_and_examples(workspace):
    doc = workspace.client.get('/openapi.json').json()
    for collection in ('brands', 'models'):
        for path, methods in ((f'/admin/{collection}', ('post', 'get')),
                              (f'/admin/{collection}/{{id}}', ('get', 'patch', 'delete'))):
            for method in methods:
                op = doc['paths'][path][method]
                assert op['security'] == [{'BearerAuth': []}]
                assert {'401', '403', '422', '500', '503'} <= set(op['responses'])
        deletion = doc['paths'][f'/admin/{collection}/{{id}}']['delete']['responses']['204']
        assert 'content' not in deletion
    schemas = doc['components']['schemas']
    assert schemas['Brand']['examples'] and schemas['Model']['examples']
    assert schemas['BrandRequest']['properties']['name']['examples']
    assert schemas['ModelRequest']['additionalProperties'] is False
