"""Opt-in comparison on disposable schemas in the dedicated test PostgreSQL."""
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
import pytest

from app.config import ConfigurationError
from app.experiment import create_app
from app.experiment_permissions import OPERATIONS, require_experiment_permissions
from app.main import create_app as normal_app
from scripts.experiment_permissions import configure
from test_administration import deployment, workspace
from test_rentals_api import db, fleet
from test_finish_api import state


@pytest.fixture(params=['v0', 'v1'])
def experiment(fleet, request):
    ws = fleet
    configure(ws.settings.schema, enable=True)
    original = ws.client
    with TestClient(create_app(ws.settings)) as client:
        ws.client = client
        ws.prefix = '/api/' + request.param
        try:
            yield ws
        finally:
            ws.client = original
            configure(ws.settings.schema, enable=False)


def post(ws, path, body=None, *, admin=False, key=None, headers=None):
    return ws.client.post(ws.prefix + path, json=body,
        headers={**(headers if headers is not None else ws.headers if admin else ws.client_headers),
                 'Idempotency-Key': str(key or uuid4())})


def test_five_commands_commit_replay_business_failures_and_dispatch(experiment, monkeypatch):
    ws = experiment
    calls = []
    import app.comparison as comparison
    import app.rentals as rental_adapter
    import app.maintenance as maintenance_adapter

    def forbidden(*args, **kwargs):
        pytest.fail('Route dispatched to the wrong implementation')

    def watch(module, name):
        original = getattr(module, name)
        def traced(*args, **kwargs):
            calls.append(name)
            return original(*args, **kwargs)
        monkeypatch.setattr(module, name, traced)

    python_commands = [(rental_adapter, n) for n in ('run_start_rental', 'run_finish_rental', 'run_retry_payment')]
    python_commands += [(maintenance_adapter, n) for n in ('run_open_maintenance', 'run_close_maintenance')]
    if ws.prefix.endswith('v0'):
        original = comparison.call_function
        def traced_sql(settings, name, parameters):
            calls.append('run_' + name)
            return original(settings, name, parameters)
        monkeypatch.setattr(comparison, 'call_function', traced_sql)
        for module, name in python_commands:
            monkeypatch.setattr(module, name, forbidden)
    else:
        monkeypatch.setattr(comparison, 'call_function', forbidden)
        for module, name in python_commands:
            watch(module, name)

    body = {'vehicle_id': ws.vehicles[0], 'tariff_id': ws.tariffs[1], 'service_ids': [ws.services[1]]}
    key = uuid4()
    response = post(ws, '/rentals', body, key=key)
    assert response.status_code == 201, response.text
    trip = response.json()
    committed = state(ws)
    assert post(ws, '/rentals', body, key=key).json() == trip
    assert state(ws) == committed
    changed = post(ws, '/rentals', {**body, 'vehicle_id': ws.vehicles[1]}, key=key)
    assert changed.status_code == 409 and changed.json() == {'code': 'KEY_REUSED', 'field': 'request_key'}
    assert state(ws) == committed
    assert db(ws, 'SELECT status FROM vehicles WHERE id=%s', (ws.vehicles[0],)) == [('rented',)]
    assert db(ws, 'SELECT count(*) FROM rental_services')[0][0] == 1
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    path = f"/rentals/{trip['rental_id']}/finish"
    key = uuid4()
    response = post(ws, path, {'end_km': 110, 'end_fuel': 14}, key=key)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt['price'] == receipt['debt'] == '149.90'
    assert receipt['payment_status'] == 'failed' and receipt['vehicle_status'] == 'maintenance'
    assert receipt['maintenance_id'] is not None
    committed = state(ws)
    assert post(ws, path, {'end_km': 110, 'end_fuel': 14}, key=key).json() == receipt
    assert state(ws) == committed
    assert db(ws, 'SELECT status FROM rentals') == [('completed',)]
    assert db(ws, 'SELECT source_rental_id FROM maintenance') == [(trip['rental_id'],)]
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    key = uuid4()
    path = f"/rentals/{trip['rental_id']}/payments"
    response = post(ws, path, key=key)
    assert response.status_code == 201, response.text
    payment = response.json()
    assert payment['amount'] == '149.90' and payment['debt'] == '0.00' and payment['status'] == 'succeeded'
    committed = state(ws)
    assert post(ws, path, key=key).json() == payment
    assert post(ws, path).json()['code'] == 'ALREADY_PAID'
    assert state(ws) == committed
    assert db(ws, 'SELECT status FROM payments ORDER BY id') == [('failed',), ('succeeded',)]
    key = uuid4()
    response = post(ws, '/maintenance', {'vehicle_id': ws.vehicles[1], 'reason': ' Inspection '}, admin=True, key=key)
    assert response.status_code == 201, response.text
    job = response.json()
    assert job['reason'] == 'Inspection' and job['vehicle_status'] == 'maintenance'
    committed = state(ws)
    assert post(ws, '/maintenance', {'vehicle_id': ws.vehicles[1], 'reason': 'Inspection'}, admin=True, key=key).json() == job
    assert state(ws) == committed
    path = f"/maintenance/{job['maintenance_id']}/close"
    rejected = post(ws, path, {'end_km': 111, 'end_fuel': 14}, admin=True)
    assert rejected.status_code == 409 and rejected.json() == {'code': 'FUEL_TOO_LOW', 'field': 'end_fuel'}
    assert state(ws) == committed
    key = uuid4()
    response = post(ws, path, {'end_km': 111, 'end_fuel': 15}, admin=True, key=key)
    assert response.status_code == 200, response.text
    closed = response.json()
    assert closed['vehicle_status'] == 'available'
    committed = state(ws)
    assert post(ws, path, {'end_km': 111, 'end_fuel': 15}, admin=True, key=key).json() == closed
    assert post(ws, path, {'end_km': 111, 'end_fuel': 15}, admin=True).json()['code'] == 'ALREADY_CLOSED'
    assert state(ws) == committed
    assert db(ws, 'SELECT kilometrage,fuel_level,status FROM vehicles WHERE id=%s', (ws.vehicles[1],)) == [(111, 15, 'available')]
    assert db(ws, 'SELECT opened_by,closed_by FROM maintenance WHERE id=%s', (job['maintenance_id'],)) == [(ws.admin_id, ws.admin_id)]
    assert set(r[0] for r in db(ws, "SELECT actor_id FROM audit_log WHERE entity='rentals'")) == {ws.regular_id}
    assert db(ws, "SELECT count(*) FROM audit_log WHERE entity='vehicles' AND actor_id=%s", (ws.admin_id,))[0][0] == 2
    assert set(calls) == {name for _, name in python_commands}


def test_late_technical_failure_rolls_back_payment_vehicle_trip_and_audit(experiment):
    ws = experiment
    response = post(ws, '/rentals', {'vehicle_id': ws.vehicles[0], 'tariff_id': ws.tariffs[1]})
    assert response.status_code == 201, response.text
    trip = response.json()
    db(ws, '''CREATE FUNCTION fail_experiment() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS(SELECT FROM payments WHERE rental_id=(SELECT id FROM rentals WHERE status='completed')) THEN
                RAISE EXCEPTION 'failure injection did not reach payment';
            END IF;
            RAISE EXCEPTION USING ERRCODE='XX000', MESSAGE='private failure after payment';
        END $$;
        CREATE TRIGGER fail_experiment AFTER INSERT ON maintenance
        FOR EACH ROW EXECUTE FUNCTION fail_experiment();''')
    before = state(ws)
    key = uuid4()
    path = f"/rentals/{trip['rental_id']}/finish"
    response = post(ws, path, {'end_km': 110, 'end_fuel': 14}, key=key)
    assert response.status_code == 500 and response.json() == {'code': 'INTERNAL_ERROR'}
    assert state(ws) == before
    db(ws, 'DROP TRIGGER fail_experiment ON maintenance')
    response = post(ws, path, {'end_km': 110, 'end_fuel': 14}, key=key)
    assert response.status_code == 200, response.text
    assert db(ws, 'SELECT count(*) FROM payments')[0][0] == 1
    assert db(ws, 'SELECT count(*) FROM maintenance')[0][0] == 1


def test_auth_current_identity_roles_and_validation(experiment):
    ws = experiment
    routes = [('/rentals', {'vehicle_id': ws.vehicles[0], 'tariff_id': ws.tariffs[0]}, False),
              ('/rentals/1/finish', {'end_km': 110, 'end_fuel': 15}, False),
              ('/rentals/1/payments', None, False),
              ('/maintenance', {'vehicle_id': ws.vehicles[1], 'reason': 'Inspect'}, True),
              ('/maintenance/1/close', {'end_km': 110, 'end_fuel': 15}, True)]
    before = state(ws)
    for path, body, admin in routes:
        assert post(ws, path, body, headers={}).status_code == 401
        assert post(ws, path, body, headers={'Authorization': 'Bearer invalid'}).status_code == 401
        wrong_role = ws.client_headers if admin else ws.headers
        assert post(ws, path, body, headers=wrong_role).status_code == 403
        response = ws.client.post(ws.prefix + path, json=body, headers=ws.headers if admin else ws.client_headers)
        assert response.status_code == 422
    assert post(ws, '/rentals/1/payments', {}).status_code == 422
    assert post(ws, '/rentals', {**routes[0][1], 'actor_id': ws.admin_id}).status_code == 422
    db(ws, "UPDATE users SET verification_status='blocked' WHERE id=%s", (ws.regular_id,))
    response = post(ws, '/rentals', routes[0][1])
    assert response.status_code == 403 and response.json()['code'] == 'DRIVER_NOT_ELIGIBLE'
    assert state(ws) == before


def test_preparation_revocation_and_database_protections(fleet):
    ws = fleet
    assert not any(path.startswith('/api/v') for path in normal_app(ws.settings).openapi()['paths'])
    with pytest.raises(ConfigurationError, match='not prepared'):
        create_app(ws.settings)
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as backend:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            backend.execute('SELECT * FROM start_rental(1::bigint,1::bigint,1::bigint,ARRAY[]::bigint[],NULL,gen_random_uuid())')
    for _ in range(2):
        configure(ws.settings.schema, enable=True)
    require_experiment_permissions(ws.settings)
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as backend:
        for query in ('SELECT password_hash FROM users', "UPDATE users SET role='admin'",
                      'DELETE FROM payments', 'INSERT INTO audit_log DEFAULT VALUES',
                      'UPDATE payment_simulator_config SET decline=true', 'SET ROLE carsharing_owner'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                backend.execute(query)
        # Even permitted direct writes still run the original invariant trigger.
        with pytest.raises(psycopg.errors.CheckViolation):
            backend.execute('UPDATE vehicles SET kilometrage=kilometrage-1 WHERE id=%s', (ws.vehicles[0],))
    for _ in range(2):
        configure(ws.settings.schema, enable=False)
    with pytest.raises(ConfigurationError, match='not prepared'):
        create_app(ws.settings)
    with psycopg.connect(**ws.settings.connection_kwargs()) as backend:
        for signature in OPERATIONS:
            assert not backend.execute("SELECT has_function_privilege(current_user,%s,'EXECUTE')",
                                       (ws.settings.schema + '.' + signature,)).fetchone()[0]
    # Normal Python operations remain usable after rollback of experimental rights.
    response = ws.client.post('/rentals', json={'vehicle_id': ws.vehicles[0], 'tariff_id': ws.tariffs[1]},
                             headers={**ws.client_headers, 'Idempotency-Key': str(uuid4())})
    assert response.status_code == 201, response.text


def test_openapi_pairs_share_contract_and_keep_original_routes(fleet):
    configure(fleet.settings.schema, enable=True)
    spec = create_app(fleet.settings).openapi()['paths']
    def contract(value):
        if isinstance(value, dict):
            return {key: contract(item) for key, item in value.items() if key != 'title'}
        if isinstance(value, list):
            return [contract(item) for item in value]
        return value

    for path in ('/rentals', '/rentals/{id}/finish', '/rentals/{id}/payments', '/maintenance', '/maintenance/{id}/close'):
        a, b = [spec[f'/api/{version}{path}']['post'] for version in ('v0', 'v1')]
        for field in ('parameters', 'requestBody', 'responses', 'security'):
            # FastAPI derives descriptive schema titles from the versioned URL.
            assert contract(a.get(field)) == contract(b.get(field)), (path, field)
        assert a['tags'] == ['Сравнение v0 · SQL'] and b['tags'] == ['Сравнение v1 · Python']
        assert path in spec
    configure(fleet.settings.schema, enable=False)


def test_startup_rejects_partial_acl_or_unsafe_path(deployment):
    from psycopg import sql
    configure(deployment.schema, enable=True)
    with psycopg.connect() as operator:
        operator.execute(sql.SQL('REVOKE EXECUTE ON FUNCTION {}.retry_payment(bigint,bigint,uuid) FROM carsharing_api').format(
            sql.Identifier(deployment.schema)))
    with pytest.raises(ConfigurationError, match='not prepared'):
        create_app(deployment)
    configure(deployment.schema, enable=True)
    with psycopg.connect() as operator:
        operator.execute(sql.SQL('ALTER FUNCTION {}.retry_payment(bigint,bigint,uuid) RESET search_path').format(
            sql.Identifier(deployment.schema)))
    with pytest.raises(ConfigurationError, match='not prepared'):
        create_app(deployment)
    configure(deployment.schema, enable=False)
