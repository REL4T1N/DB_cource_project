"""TB09: current eligibility, optimistic versions, shared client locks and atomic admission audit."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from threading import Barrier

import psycopg
from psycopg import sql
import pytest

from scripts.manage_db import prepare_database
from test_administration import deployment, login_headers, workspace
from test_finish_api import finish, state as rental_state
from test_payments_api import pay
from test_rentals_api import db, fleet, start
from test_verifications import (card, decide, document, state as verification_state,
                                 submit, user_audit, wait_for_lock)


def block(ws, version, *, user_id=None, headers=None, **changes):
    return ws.client.post(f'/admin/users/{ws.regular_id if user_id is None else user_id}/block',
                          headers=ws.headers if headers is None else headers,
                          json={'expected_version': version, 'reason': 'Service policy violation', **changes})


def unblock(ws, version, *, user_id=None, headers=None, **changes):
    return ws.client.post(f'/admin/users/{ws.regular_id if user_id is None else user_id}/unblock',
                          headers=ws.headers if headers is None else headers,
                          json={'expected_version': version, **changes})


def profile(ws):
    response = ws.client.get('/me', headers=ws.client_headers)
    assert response.status_code == 200
    return response.json()


def state(ws):
    return verification_state(ws), rental_state(ws)


def test_block_active_client_return_pay_unblock_reapprove_with_original_token(fleet):
    ws = fleet
    original_headers = dict(ws.client_headers)
    before_profile = profile(ws)
    trip = start(ws, tariff_id=ws.tariffs[1]).json()
    reason = '  Service policy violation  '
    response = block(ws, before_profile['review_version'], reason=reason)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['verification_status'] == 'blocked' and result['review_version'] == 3
    assert result['decision_reason'] == reason.strip() and result['decision_by'] == ws.admin_id
    assert result['next_action'] == 'contact_admin' and result['has_driving_license']
    assert result['review_submitted_at'] == before_profile['review_submitted_at']
    assert result['decision_at'].endswith('+03:00')
    blocked_profile = profile(ws)
    assert blocked_profile['verification_status'] == 'blocked' and blocked_profile['decision_reason'] == reason.strip()
    assert login_headers(ws.client, ws.regular)  # A blocked client can still log in.
    before = state(ws)
    assert start(ws, vehicle_id=ws.vehicles[1]).status_code == 403
    assert ws.client.put('/me/driving-license', json=document(), headers=original_headers).status_code == 403
    assert state(ws) == before
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    receipt = finish(ws, trip['rental_id']).json()
    assert receipt['status'] == 'completed' and receipt['payment_status'] == 'failed'
    db(ws, 'UPDATE payment_simulator_config SET decline=false')
    payment = pay(ws, trip['rental_id'])
    assert payment.status_code == 201 and payment.json()['debt'] == '0.00'
    pending = unblock(ws, 3)
    assert pending.status_code == 200, pending.text
    pending = pending.json()
    assert pending['verification_status'] == 'pending' and pending['review_version'] == 4
    assert pending['next_action'] == 'wait_for_review'
    for field in ('decision_by', 'decision_at', 'decision_reason'):
        assert pending[field] is None
    assert pending['review_submitted_at'] > before_profile['review_submitted_at']
    queue = ws.client.get('/admin/verifications', headers=ws.headers).json()
    assert queue['items'][0]['id'] == ws.regular_id and queue['items'][0]['review_version'] == 4
    assert card(ws)['review_version'] == 4
    assert start(ws).status_code == 403
    assert decide(ws, 4).status_code == 200
    assert profile(ws)['next_action'] == 'choose_vehicle'
    assert ws.client_headers == original_headers
    assert start(ws).status_code == 201


def test_client_without_license_stays_out_of_queue_until_submission(workspace):
    ws = workspace
    assert block(ws, 0).status_code == 200
    assert ws.client.get('/admin/verifications?status=blocked', headers=ws.headers).json()['total'] == 0
    response = unblock(ws, 1)
    assert response.status_code == 200
    result = response.json()
    assert result['review_version'] == 2 and result['review_submitted_at'] is None
    assert result['next_action'] == 'submit_license' and not result['has_driving_license']
    assert ws.client.get('/admin/verifications', headers=ws.headers).json()['total'] == 0
    assert ws.client.get(f'/admin/verifications/{ws.regular_id}', headers=ws.headers).status_code == 404
    assert decide(ws, 2).json()['code'] == 'REVIEW_CHANGED'
    _, submitted = submit(ws)
    assert submitted['review_version'] == 3
    assert ws.client.get('/admin/verifications', headers=ws.headers).json()['items'][0]['id'] == ws.regular_id
    assert decide(ws, 3).status_code == 200


@pytest.mark.parametrize('status', ['pending', 'verified', 'rejected'])
def test_all_allowed_source_states_and_safe_audit(workspace, status):
    ws = workspace
    _, submitted = submit(ws)
    version = submitted['review_version']
    if status != 'pending':
        assert decide(ws, version, 'approve' if status == 'verified' else 'reject',
                      'Correction needed' if status == 'rejected' else None).status_code == 200
        version += 1
    old_profile = profile(ws)
    reason = 'Sensitive reason for profile only'
    assert block(ws, version, reason=reason).status_code == 200
    blocked = profile(ws)
    entry = user_audit(ws)[-1]
    assert entry[0] == ws.admin_id and entry[1]['verification_status'] == status
    assert entry[2]['verification_status'] == 'blocked'
    assert entry[1]['review_version'] == version and entry[2]['review_version'] == version+1
    assert entry[2]['decision_by'] == ws.admin_id and entry[2]['decision_reason_present']
    assert datetime.fromisoformat(entry[2]['decision_at']) == datetime.fromisoformat(blocked['decision_at'])
    assert reason not in json.dumps(entry)
    assert not {'password', 'password_hash', 'driving_license_id', 'decision_reason'} & entry[2].keys()
    assert ws.client.get('/admin/verifications?status=blocked', headers=ws.headers).json()['items'][0]['id'] == ws.regular_id
    assert unblock(ws, version+1).status_code == 200
    entry = user_audit(ws)[-1]
    assert entry[1]['verification_status'] == 'blocked' and entry[2]['verification_status'] == 'pending'
    assert entry[2]['review_version'] == version+2 and entry[2]['decision_by'] is None
    assert not entry[2]['decision_reason_present']
    assert card(ws)['review_submitted_at'] > old_profile['review_submitted_at']


def test_stale_versions_invalid_states_and_repeat_are_conflicts(workspace):
    ws = workspace
    before = state(ws)
    assert unblock(ws, 0).json()['code'] == 'REVIEW_CHANGED'
    assert block(ws, 1).json()['code'] == 'REVIEW_CHANGED'
    assert state(ws) == before
    assert block(ws, 0).status_code == 200
    before = state(ws)
    for response in (block(ws, 0), block(ws, 1), unblock(ws, 0)):
        assert response.status_code == 409 and response.json() == {'code': 'REVIEW_CHANGED'}
    assert state(ws) == before
    assert unblock(ws, 1).status_code == 200
    before = state(ws)
    assert unblock(ws, 2).json()['code'] == 'REVIEW_CHANGED'
    assert state(ws) == before


@pytest.mark.parametrize('operation', ['block', 'unblock'])
def test_role_and_target_boundaries(workspace, operation):
    ws = workspace
    call = block if operation == 'block' else unblock
    before = state(ws)
    assert call(ws, 0, headers={}).status_code == 401
    assert call(ws, 0, headers=ws.client_headers).status_code == 403
    assert call(ws, 0, user_id=ws.admin_id).status_code == 404
    assert call(ws, 0, user_id=2**63-1).status_code == 404
    assert state(ws) == before


@pytest.mark.parametrize('operation', ['block', 'unblock'])
@pytest.mark.parametrize('version', [True, 1.0, '1', None, -1, 2**31])
def test_strict_version_validation(workspace, operation, version):
    before = state(workspace)
    response = (block if operation == 'block' else unblock)(workspace, version)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'
    assert state(workspace) == before


@pytest.mark.parametrize('reason', ['', '  ', None, 123, True, 'private\x00reason'])
def test_reason_validation(workspace, reason):
    before = state(workspace)
    response = block(workspace, 0, reason=reason)
    assert response.status_code == 422 and response.json()['code'] == 'VALIDATION_ERROR'
    assert state(workspace) == before


def test_required_fields_extra_fields_query_and_bigint(workspace):
    ws = workspace
    before = state(ws)
    for operation, body in (('block', {'expected_version': 0, 'reason': 'Reason'}), ('unblock', {'expected_version': 0})):
        path = f'/admin/users/{ws.regular_id}/{operation}'
        for field in body:
            assert ws.client.post(path, headers=ws.headers, json={k: v for k, v in body.items() if k != field}).status_code == 422
        for changes in ({'actor_id': ws.admin_id}, {'verification_status': 'verified'}, {'review_version': 0}, {'user_id': ws.regular_id}):
            assert ws.client.post(path, headers=ws.headers, json={**body, **changes}).status_code == 422
        assert ws.client.post(path, params={'actor_id': ws.admin_id}, headers=ws.headers, json=body).status_code == 422
        for identifier in ('0', '-1', 'true', '1.0', '9223372036854775808'):
            assert ws.client.post(f'/admin/users/{identifier}/{operation}', headers=ws.headers, json=body).status_code == 422
    assert unblock(ws, 0, reason='Extra').status_code == 422
    assert state(ws) == before


@pytest.mark.parametrize('first', ['block', 'start'])
def test_block_and_start_share_client_row_lock_in_both_orders(fleet, first):
    ws = fleet
    calls = {'block': lambda: block(ws, 2), 'start': lambda: start(ws)}
    functions = {'block': 'set_client_block', 'start': 'lock_users'}
    second = 'start' if first == 'block' else 'block'
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.users WHERE id=%s FOR UPDATE').format(sql.Identifier(ws.settings.schema)), (ws.regular_id,))
        try:
            winning = pool.submit(calls[first])
            wait_for_lock(ws.settings, functions[first])
            waiting = pool.submit(calls[second])
            wait_for_lock(ws.settings, functions[second], waiters=2 if functions[first] == functions[second] else 1)
        finally:
            blocker.commit()
        assert winning.result(timeout=10).status_code == (200 if first == 'block' else 201)
        response = waiting.result(timeout=10)
        assert response.status_code == (403 if first == 'block' else 200)
    assert profile(ws)['verification_status'] == 'blocked'
    assert db(ws, 'SELECT count(*) FROM rentals')[0][0] == (0 if first == 'block' else 1)
    assert user_audit(ws)[-1][2]['review_version'] == 3


@pytest.mark.parametrize('operation', ['block', 'unblock'])
def test_concurrent_same_version_changes_once(workspace, operation):
    ws = workspace
    version = 0
    if operation == 'unblock':
        assert block(ws, 0).status_code == 200
        version = 1
    call = block if operation == 'block' else unblock
    barrier = Barrier(2)
    def attempt(_):
        barrier.wait(timeout=10)
        return call(ws, version)
    audit_count = len(user_audit(ws))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert next(r for r in results if r.status_code == 409).json()['code'] == 'REVIEW_CHANGED'
    assert len(user_audit(ws)) == audit_count+1
    assert profile(ws)['review_version'] == version+1


@pytest.mark.parametrize('first', ['block', 'edit', 'approve'])
def test_waiting_operations_refresh_document_or_review_state(workspace, first):
    ws = workspace
    data, _ = submit(ws)
    calls = {'block': lambda: block(ws, 1), 'approve': lambda: decide(ws, 1),
             'edit': lambda: ws.client.put('/me/driving-license', headers=ws.client_headers,
                                           json={**data, 'categories': ['C']})}
    functions = {'block': 'set_client_block', 'approve': 'users', 'edit': 'users'}
    second = 'approve' if first == 'block' else 'block'
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.users WHERE id=%s FOR UPDATE').format(sql.Identifier(ws.settings.schema)), (ws.regular_id,))
        try:
            winning = pool.submit(calls[first])
            wait_for_lock(ws.settings, functions[first])
            waiting = pool.submit(calls[second])
            wait_for_lock(ws.settings, functions[second], waiters=2 if functions[first] == functions[second] else 1)
        finally:
            blocker.commit()
        assert winning.result(timeout=10).status_code == 200
        result = waiting.result(timeout=10)
        assert result.status_code == 409 and result.json()['code'] == 'REVIEW_CHANGED'
    assert profile(ws)['review_version'] == 2
    assert len(user_audit(ws)) == 2


def test_actor_role_is_checked_again_after_wait(workspace):
    ws = workspace
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.users WHERE id=%s FOR UPDATE').format(sql.Identifier(ws.settings.schema)), (ws.regular_id,))
        try:
            pending = pool.submit(block, ws, 0)
            wait_for_lock(ws.settings, 'set_client_block')
            blocker.execute(sql.SQL("UPDATE {}.users SET role='client',verification_status='pending' WHERE id=%s").format(sql.Identifier(ws.settings.schema)), (ws.admin_id,))
        finally:
            blocker.commit()
        result = pending.result(timeout=10)
        assert result.status_code == 403 and result.json()['code'] == 'FORBIDDEN'
    assert profile(ws)['review_version'] == 0 and user_audit(ws) == []


@pytest.mark.parametrize('operation', ['block', 'unblock'])
@pytest.mark.parametrize('sqlstate,failures,status', [('40001', 1, 200), ('40P01', 2, 200),
    ('40001', 3, 503), ('40P01', 3, 503), ('XX000', 1, 500), ('23505', 1, 500)])
def test_audit_failure_rolls_back_status_reason_version_and_audit(workspace, monkeypatch, operation, sqlstate, failures, status, caplog):
    ws = workspace
    version = 0
    if operation == 'unblock':
        assert block(ws, 0).status_code == 200
        version = 1
    db(ws, 'CREATE SEQUENCE block_attempts')
    db(ws, sql.SQL('''CREATE FUNCTION fail_block_audit() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN IF NEW.entity='users' AND nextval({sequence}) <= {failures} THEN
            RAISE EXCEPTION USING ERRCODE={state}, MESSAGE='private audit failure';
        END IF; RETURN NEW; END; $$;
        CREATE TRIGGER fail_block_audit AFTER INSERT ON audit_log FOR EACH ROW EXECUTE FUNCTION fail_block_audit();''').format(
        sequence=sql.Literal(ws.settings.schema + '.block_attempts'), failures=sql.Literal(failures), state=sql.Literal(sqlstate)))
    before = state(ws)
    connect = psycopg.connect
    connections = []
    def tracked_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        if kwargs.get('user') == ws.settings.user:
            connections.append(conn)
        return conn
    monkeypatch.setattr(psycopg, 'connect', tracked_connect)
    attempt = lambda: block(ws, version, reason='Sensitive reason') if operation == 'block' else unblock(ws, version)
    response = attempt()
    assert response.status_code == status, response.text
    assert all(conn.closed for conn in connections)
    expected_attempts = min(failures+1, 3) if sqlstate in ('40001', '40P01') else 1
    assert db(ws, 'SELECT last_value,is_called FROM block_attempts')[0] == (expected_attempts, True)
    if status != 200:
        assert response.json()['code'] == ('TEMPORARILY_UNAVAILABLE' if status == 503 else 'INTERNAL_ERROR')
        assert state(ws) == before
        assert 'private audit failure' not in response.text+caplog.text
        assert 'Sensitive reason' not in response.text+caplog.text
    db(ws, 'DROP TRIGGER fail_block_audit ON audit_log')
    if status != 200:
        assert attempt().status_code == 200
    assert profile(ws)['review_version'] == version+1


def test_repeat_migrations_safe_search_path_and_sql_validation(workspace):
    ws = workspace
    assert block(ws, 0).status_code == 200
    before = state(ws)
    for _ in range(2):
        prepare_database(ws.settings.schema, ws.settings.password)
    assert state(ws) == before
    assert unblock(ws, 1).status_code == 200
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        for command in ("UPDATE users SET role='admin'", 'DELETE FROM audit_log'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(command)
        signature = ws.settings.schema+'.set_client_block(bigint,bigint,integer,boolean,text)'
        assert conn.execute("SELECT has_function_privilege('public',%s,'EXECUTE')", (signature,)).fetchone() == (False,)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)')
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')", (ws.regular_id,))
        conn.execute('SET search_path=pg_temp,public')
        statement = sql.SQL('SELECT * FROM {}.set_client_block(%s,%s,%s,%s,%s)').format(sql.Identifier(ws.settings.schema))
        with pytest.raises(psycopg.errors.RaiseException, match='FORBIDDEN'):
            conn.execute(statement, (ws.regular_id, ws.regular_id, 2, True, 'Reason'))
        for version, blocked, reason in ((None, True, 'Reason'), (-1, True, 'Reason'),
                                        (2, None, 'Reason'), (2, True, ''), (2, False, 'Extra')):
            with pytest.raises(psycopg.errors.RaiseException, match='INVALID_REVIEW'):
                conn.execute(statement, (ws.admin_id, ws.regular_id, version, blocked, reason))


def test_openapi_exposes_administrative_blocking_contract(workspace):
    doc = workspace.client.get('/openapi.json').json()
    for path in ('/admin/users/{id}/block', '/admin/users/{id}/unblock'):
        op = doc['paths'][path]['post']
        assert op['security'] == [{'BearerAuth': []}]
        assert {'200', '401', '403', '404', '409', '422', '500', '503'} <= set(op['responses'])
    schemas = doc['components']['schemas']
    assert set(schemas['BlockClientRequest']['required']) == {'expected_version', 'reason'}
    assert schemas['UnblockClientRequest']['required'] == ['expected_version']
    assert schemas['BlockClientRequest']['additionalProperties'] is False
    assert schemas['ClientAccessState']['examples']
