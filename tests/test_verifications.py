"""TB04: document lifecycle, SQL locks, rollback and privacy with real PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from threading import Barrier
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

from dataclasses import replace
from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.main import create_app
from app.schemas import RegisterRequest
from scripts.create_admin import provision_admin
from scripts.manage_db import OWNER, ROOT, prepare_database
from scripts.legacy_schema import FUNCTION_UPDATES, MIGRATIONS
# Reuse the real deployment and authenticated API fixtures from TB03.
from test_administration import account_data, deployment, login_headers, operator, workspace


def today():
    return datetime.now(ZoneInfo("Europe/Moscow")).date()


def document(**changes):
    return {"driving_license_id": "LICENSE-" + uuid4().hex,
            "issue_date": (today() - timedelta(days=100)).isoformat(),
            "expiration_date": (today() + timedelta(days=100)).isoformat(),
            "categories": ["B", "A"], **changes}


def submit(ws, data=None):
    data = data or document()
    response = ws.client.put("/me/driving-license", json=data, headers=ws.client_headers)
    assert response.status_code == 200, response.text
    return data, response.json()


def decide(ws, version, decision="approve", reason=None, headers=None):
    body = {"decision": decision, "expected_version": version}
    if reason is not None:
        body["reason"] = reason
    return ws.client.post(f"/admin/verifications/{ws.regular_id}/decision", json=body,
                          headers=ws.headers if headers is None else headers)


def card(ws):
    response = ws.client.get(f"/admin/verifications/{ws.regular_id}", headers=ws.headers)
    assert response.status_code == 200, response.text
    return response.json()


def user_audit(ws):
    with psycopg.connect(autocommit=True) as conn:
        return conn.execute(sql.SQL("SELECT actor_id,old_row,new_row FROM {}.audit_log "
                                    "WHERE entity='users' AND entity_id=%s ORDER BY id").format(
            sql.Identifier(ws.settings.schema)), (ws.regular_id,)).fetchall()


def state(ws):
    with psycopg.connect(autocommit=True) as conn:
        return conn.execute(sql.SQL("""SELECT
            (SELECT jsonb_agg(to_jsonb(u) ORDER BY id) FROM {}.users u),
            (SELECT jsonb_agg(to_jsonb(d) ORDER BY id) FROM {}.driving_licenses d),
            (SELECT jsonb_agg(to_jsonb(c) ORDER BY license_id,category) FROM {}.license_categories c),
            (SELECT jsonb_agg(to_jsonb(a) ORDER BY id) FROM {}.audit_log a)""").format(
            *[sql.Identifier(ws.settings.schema)] * 4)).fetchone()


def test_submission_queue_card_and_approval_with_existing_token(workspace):
    ws = workspace
    number = "  " + document()["driving_license_id"] + "  "
    data, submitted = submit(ws, document(driving_license_id=number))
    assert submitted["verification_status"] == "pending" and submitted["review_version"] == 1
    assert submitted["next_action"] == "wait_for_review" and submitted["has_driving_license"]
    assert number.strip() not in json.dumps(submitted)
    queue = ws.client.get("/admin/verifications", headers=ws.headers).json()
    assert queue["total"] == 1 and queue["items"][0]["id"] == ws.regular_id
    viewed = card(ws)
    assert viewed["id"] == ws.regular_id and viewed["review_version"] == 1
    assert viewed["driving_license"] == {**data, "driving_license_id": number.strip(), "categories": ["A", "B"]}
    assert "password_hash" not in viewed and "password" not in viewed
    response = decide(ws, viewed["review_version"])
    assert response.status_code == 200
    result = response.json()
    assert result["verification_status"] == "verified" and result["review_version"] == 2
    assert result["decision_by"] == ws.admin_id and result["decision_at"].endswith("+03:00")
    profile = ws.client.get("/me", headers=ws.client_headers).json()
    assert profile["next_action"] == "choose_vehicle" and profile["review_version"] == 2
    assert ws.client.get("/admin/verifications", headers=ws.headers).json()["total"] == 0
    audit = user_audit(ws)
    assert [row[0] for row in audit] == [ws.regular_id, ws.admin_id]
    assert audit[0][1]["review_version"] == 0 and audit[0][2]["review_version"] == 1
    assert audit[1][1]["review_version"] == 1 and audit[1][2]["review_version"] == 2


def test_rejection_correction_category_replacement_and_approval(workspace):
    ws = workspace
    data, _ = submit(ws)
    response = decide(ws, 1, "reject", "  Correct the document  ")
    assert response.status_code == 200 and response.json()["decision_reason"] == "Correct the document"
    profile = ws.client.get("/me", headers=ws.client_headers).json()
    assert profile["next_action"] == "correct_license" and profile["review_version"] == 2
    changed = {**data, "driving_license_id": "REPLACED-" + uuid4().hex, "categories": ["C"]}
    _, pending = submit(ws, changed)
    assert pending["review_version"] == 3 and pending["next_action"] == "wait_for_review"
    for field in ("decision_by", "decision_at", "decision_reason"):
        assert pending[field] is None
    assert card(ws)["driving_license"]["categories"] == ["C"]
    assert decide(ws, 1).status_code == 409
    assert decide(ws, 3).status_code == 200  # A concrete model's category is checked at rental start.
    assert ws.client.get("/me", headers=ws.client_headers).json()["next_action"] == "choose_vehicle"
    assert len(user_audit(ws)) == 4


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_identical_resubmission_preserves_decision_version_time_and_audit(workspace, decision):
    ws = workspace
    data, _ = submit(ws)
    assert decide(ws, 1, decision, "Reason" if decision == "reject" else None).status_code == 200
    before = state(ws)
    profile = ws.client.get("/me", headers=ws.client_headers).json()
    response = ws.client.put("/me/driving-license", json={**data, "categories": ["A", "B"]}, headers=ws.client_headers)
    assert response.status_code == 200 and response.json() == profile
    assert state(ws) == before


def test_changed_verified_data_returns_to_review(workspace):
    data, _ = submit(workspace)
    assert decide(workspace, 1).status_code == 200
    _, profile = submit(workspace, {**data, "categories": ["B"]})
    assert profile["verification_status"] == "pending" and profile["review_version"] == 3
    assert profile["decision_by"] is None and profile["decision_at"] is None


@pytest.mark.parametrize("changes", [
    {"driving_license_id": "  "}, {"driving_license_id": 123}, {"driving_license_id": "bad\u0000number"},
    {"issue_date": "3000-01-01"}, {"issue_date": "2020-02-30"}, {"issue_date": 1},
    {"expiration_date": "2000-01-01"}, {"expiration_date": "20300101"},
    {"categories": []}, {"categories": ["B", "B"]}, {"categories": ["b"]},
    {"categories": [" B "]}, {"categories": [True]}, {"categories": [["B"]]},
    {"user_id": 1}, {"actor_id": 1}, {"verification_status": "verified"}, {"review_version": 9},
])
def test_invalid_or_overposted_document_is_rejected_without_writes_or_echo(workspace, changes):
    before = state(workspace)
    data = document(**changes)
    response = workspace.client.put("/me/driving-license", json=data, headers=workspace.client_headers)
    assert response.status_code == 422 and response.json()["code"] == "VALIDATION_ERROR"
    if isinstance(data["driving_license_id"], str) and data["driving_license_id"].strip():
        assert data["driving_license_id"] not in response.text
    assert state(workspace) == before


def test_all_document_fields_required_and_equal_dates_invalid(workspace):
    original = document()
    for field in original:
        data = {key: value for key, value in original.items() if key != field}
        assert workspace.client.put("/me/driving-license", json=data, headers=workspace.client_headers).status_code == 422
    data = document(issue_date=today().isoformat(), expiration_date=today().isoformat())
    assert workspace.client.put("/me/driving-license", json=data, headers=workspace.client_headers).status_code == 422
    assert user_audit(workspace) == []


def test_license_dates_are_inclusive_on_submission_and_approval(workspace):
    data = document(expiration_date=today().isoformat())
    submit(workspace, data)
    assert decide(workspace, 1).status_code == 200
    _, result = submit(workspace, document(issue_date=today().isoformat()))
    assert result["verification_status"] == "pending" and decide(workspace, 3).status_code == 200


@pytest.mark.parametrize("condition", ["minor", "eighteen-today", "expires-today", "expired", "future-issue", "no-categories"])
def test_approval_revalidates_current_age_dates_and_categories_in_sql(workspace, condition):
    submit(workspace)
    schema = sql.Identifier(workspace.settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        if condition in {"minor", "eighteen-today"}:
            conn.execute(sql.SQL("UPDATE {}.users SET birth_date=((clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date-interval '18 years')::date+%s WHERE id=%s").format(schema),
                         (1 if condition == "minor" else 0, workspace.regular_id))
        elif condition == "expires-today":
            conn.execute(sql.SQL("UPDATE {}.driving_licenses SET expiration_date=%s WHERE user_id=%s").format(schema), (today(), workspace.regular_id))
        elif condition == "expired":
            conn.execute(sql.SQL("UPDATE {}.driving_licenses SET expiration_date=%s WHERE user_id=%s").format(schema), (today()-timedelta(days=1), workspace.regular_id))
        elif condition == "future-issue":
            conn.execute(sql.SQL("UPDATE {}.driving_licenses SET issue_date=%s WHERE user_id=%s").format(schema), (today()+timedelta(days=1), workspace.regular_id))
        else:
            conn.execute(sql.SQL("DELETE FROM {}.license_categories WHERE license_id IN (SELECT id FROM {}.driving_licenses WHERE user_id=%s)").format(schema, schema), (workspace.regular_id,))
    before = state(workspace)
    response = decide(workspace, 1)
    if condition in {"eighteen-today", "expires-today"}:
        assert response.status_code == 200
    else:
        assert response.status_code == 422 and response.json() == {"code": "INVALID_LICENSE"}
        assert state(workspace) == before
        assert decide(workspace, 1, "reject", "Invalid eligibility").status_code == 200


@pytest.mark.parametrize("body", [{"decision": "reject", "expected_version": 1},
                                  {"decision": "reject", "expected_version": 1, "reason": "  "},
                                  {"decision": "reject", "expected_version": 1, "reason": "bad\u0000reason"},
                                  {"decision": "approve", "expected_version": True},
                                  {"decision": "approve", "expected_version": "1"},
                                  {"decision": "approve", "expected_version": 1.0},
                                  {"decision": "approve", "expected_version": -1},
                                  {"decision": "approve"}, {"decision": "verify", "expected_version": 1},
                                  {"decision": "approve", "expected_version": 1, "actor_id": 2}])
def test_invalid_decisions_do_not_change_application(workspace, body):
    submit(workspace)
    before = state(workspace)
    response = workspace.client.post(f"/admin/verifications/{workspace.regular_id}/decision", json=body, headers=workspace.headers)
    assert response.status_code == 422
    assert state(workspace) == before


@pytest.mark.parametrize("bad_id", ["0", "-1", "1.0", "true", "9223372036854775808"])
def test_card_and_decision_validate_bigint_path(workspace, bad_id):
    assert workspace.client.get("/admin/verifications/" + bad_id, headers=workspace.headers).status_code == 422
    response = workspace.client.post("/admin/verifications/" + bad_id + "/decision",
                                     json={"decision": "approve", "expected_version": 0}, headers=workspace.headers)
    assert response.status_code == 422


def test_access_boundaries_missing_application_and_blocked_user(workspace):
    ws = workspace
    assert ws.client.put("/me/driving-license", json=document()).status_code == 401
    assert ws.client.put("/me/driving-license", json=document(), headers=ws.headers).status_code == 403
    assert ws.client.get(f"/admin/verifications/{ws.regular_id}", headers=ws.headers).status_code == 404
    data, _ = submit(ws)
    assert ws.client.get(f"/admin/verifications/{ws.regular_id}", headers=ws.client_headers).status_code == 403
    assert decide(ws, 1, headers=ws.client_headers).status_code == 403
    assert ws.client.get(f"/admin/verifications/{ws.admin_id}", headers=ws.headers).status_code == 404
    assert ws.client.get("/admin/verifications/9223372036854775807", headers=ws.headers).status_code == 404
    assert ws.client.get(f"/admin/verifications/{ws.regular_id}?actor_id={ws.admin_id}", headers=ws.headers).status_code == 422
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("UPDATE {}.users SET verification_status='blocked' WHERE id=%s").format(sql.Identifier(ws.settings.schema)), (ws.regular_id,))
    before = state(ws)
    response = ws.client.put("/me/driving-license", json=data, headers=ws.client_headers)
    assert response.status_code == 403 and response.json()["code"] == "DRIVER_NOT_ELIGIBLE"
    assert state(ws) == before


def test_two_clients_cannot_submit_same_license_number(workspace):
    ws = workspace
    other = account_data()
    other_id = ws.client.post("/auth/register", json=other).json()["id"]
    other_headers = login_headers(ws.client, other)
    number = "RACE-" + uuid4().hex
    barrier = Barrier(2)

    def attempt(headers):
        barrier.wait(timeout=10)
        return ws.client.put("/me/driving-license", json=document(driving_license_id=number), headers=headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [ws.client_headers, other_headers]))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert next(result for result in results if result.status_code == 409).json()["code"] == "LICENSE_ALREADY_USED"
    with psycopg.connect(autocommit=True) as conn:
        assert conn.execute(sql.SQL("SELECT count(*) FROM {}.driving_licenses WHERE driving_license_id=%s").format(sql.Identifier(ws.settings.schema)), (number,)).fetchone()[0] == 1
        assert conn.execute(sql.SQL("SELECT sum(review_version) FROM {}.users WHERE id=ANY(%s)").format(sql.Identifier(ws.settings.schema)), ([ws.regular_id, other_id],)).fetchone()[0] == 1


def test_two_administrators_decide_once_and_stale_version_is_conflict(workspace):
    ws = workspace
    submit(ws)
    another = account_data()
    provision_admin(ws.settings, RegisterRequest.model_validate(another), *operator())
    other_headers = login_headers(ws.client, another)
    barrier = Barrier(2)

    def attempt(item):
        headers, decision = item
        barrier.wait(timeout=10)
        return decide(ws, 1, decision, "Reject reason" if decision == "reject" else None, headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [(ws.headers, "approve"), (other_headers, "reject")]))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert next(result for result in results if result.status_code == 409).json() == {"code": "REVIEW_CHANGED"}
    assert card(ws)["review_version"] == 2 and len(user_audit(ws)) == 2
    assert decide(ws, 2).json() == {"code": "REVIEW_CHANGED"}


def wait_for_lock(settings, relation_or_function, *, waiters=1):
    deadline = time.monotonic() + 2
    with psycopg.connect(autocommit=True) as conn:
        while time.monotonic() < deadline:
            if conn.execute("SELECT count(*) >= %s FROM pg_stat_activity WHERE pid<>pg_backend_pid() "
                            """AND wait_event_type='Lock' AND strpos(replace(query,'"',''),%s)>0""",
                            (waiters, f'{settings.schema}.{relation_or_function}')).fetchone()[0]:
                return
            time.sleep(0.01)
    raise AssertionError("Operation did not reach the expected database lock")


def test_edit_queued_before_approval_prevents_unreviewed_data_being_approved(workspace):
    ws = workspace
    data, _ = submit(ws)
    changed = {**data, "categories": ["C"]}
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(sql.SQL("SELECT id FROM {}.users WHERE id=%s FOR UPDATE").format(sql.Identifier(ws.settings.schema)), (ws.regular_id,))
        try:
            editing = pool.submit(ws.client.put, "/me/driving-license", json=changed, headers=ws.client_headers)
            wait_for_lock(ws.settings, "users")
            reviewing = pool.submit(decide, ws, 1)
            wait_for_lock(ws.settings, "users", waiters=2)
        finally:
            blocker.commit()
        assert editing.result(timeout=10).status_code == 200
        response = reviewing.result(timeout=10)
        assert response.status_code == 409 and response.json()["code"] == "REVIEW_CHANGED"
    viewed = card(ws)
    assert viewed["review_version"] == 2 and viewed["verification_status"] == "pending"
    assert viewed["driving_license"]["categories"] == ["C"]


def test_decision_rechecks_admin_role_after_wait(workspace):
    ws = workspace
    submit(ws)
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        blocker.execute(sql.SQL("SELECT id FROM {}.users WHERE id=%s FOR UPDATE").format(sql.Identifier(ws.settings.schema)), (ws.regular_id,))
        try:
            reviewing = pool.submit(decide, ws, 1)
            wait_for_lock(ws.settings, "users")
            blocker.execute(sql.SQL("UPDATE {}.users SET role='client',verification_status='pending' WHERE id=%s").format(sql.Identifier(ws.settings.schema)), (ws.admin_id,))
        finally:
            blocker.commit()
        response = reviewing.result(timeout=10)
        assert response.status_code == 403 and response.json()["code"] == "FORBIDDEN"
    assert len(user_audit(ws)) == 1


def fleet(ws):
    schema = sql.Identifier(ws.settings.schema)
    with psycopg.connect() as conn:
        brand = conn.execute(sql.SQL("INSERT INTO {}.brands(name) VALUES ('Verification fleet') RETURNING id").format(schema)).fetchone()[0]
        model = conn.execute(sql.SQL("INSERT INTO {}.models(brand_id,name,category) VALUES (%s,'Model','B') RETURNING id").format(schema), (brand,)).fetchone()[0]
        car = conn.execute(sql.SQL("INSERT INTO {}.vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,"
                                  "fuel_level,kilometrage,status,commissioned_at) VALUES (%s,'VERIFY1','TEST0000000000001',2020,'petrol',50,100,'available',clock_timestamp()-interval '1 day') RETURNING id").format(schema), (model,)).fetchone()[0]
        tariff = conn.execute(sql.SQL("INSERT INTO {}.tariffs(name,billing_mode,unit_rate) VALUES ('Verification rate','km',4) RETURNING id").format(schema)).fetchone()[0]
    return car, tariff


def test_document_submission_waits_for_start_and_rejects_active_rental(workspace):
    ws = workspace
    data, _ = submit(ws)
    assert decide(ws, 1).status_code == 200
    car, tariff = fleet(ws)
    before = card(ws)
    from app.rental_start import start_rental
    from app.transactions import operation

    with ThreadPoolExecutor(max_workers=1) as pool:
        with operation(ws.client.app.state.rentals.session_factory, ws.regular_id) as session:
            start_rental(session, ws.regular_id, car, tariff, [], None, uuid4())
            editing = pool.submit(ws.client.put, "/me/driving-license", json={**data, "categories": ["C"]}, headers=ws.client_headers)
            wait_for_lock(ws.settings, "users")
        response = editing.result(timeout=10)
        assert response.status_code == 409 and response.json()["code"] == "ACTIVE_RENTAL"
    assert card(ws) == before
    assert ws.client.put("/me/driving-license", json=data, headers=ws.client_headers).status_code == 409


@pytest.mark.parametrize("operation", ["submission", "decision"])
def test_audit_failure_rolls_back_document_categories_status_and_version(workspace, operation, caplog):
    ws = workspace
    data, _ = submit(ws)
    before = state(ws)
    schema = sql.Identifier(ws.settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("""CREATE FUNCTION {}.fail_verification_audit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.entity='users' THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='private audit failure'; END IF; RETURN NEW; END; $$;
            CREATE TRIGGER fail_verification_audit AFTER INSERT ON {}.audit_log
            FOR EACH ROW EXECUTE FUNCTION {}.fail_verification_audit();""").format(schema, schema, schema))
        try:
            if operation == "submission":
                response = ws.client.put("/me/driving-license", json={**data, "driving_license_id": "CHANGED-" + uuid4().hex, "categories": ["C"]}, headers=ws.client_headers)
            else:
                response = decide(ws, 1)
            assert response.status_code == 500 and response.json() == {"code": "INTERNAL_ERROR"}
            assert "private audit failure" not in response.text + caplog.text
            assert data["driving_license_id"] not in response.text + caplog.text
            assert state(ws) == before
        finally:
            conn.execute(sql.SQL("DROP TRIGGER fail_verification_audit ON {}.audit_log; DROP FUNCTION {}.fail_verification_audit();").format(schema, schema))
    if operation == "submission":
        assert submit(ws, {**data, "categories": ["C"]})[1]["review_version"] == 2
    else:
        assert decide(ws, 1).status_code == 200


@pytest.mark.parametrize("state_code,fail_count", [("40001", 1), ("40001", 3), ("40P01", 3)])
def test_aborted_transaction_replays_are_bounded_and_atomic(workspace, state_code, fail_count):
    ws = workspace
    schema = sql.Identifier(ws.settings.schema)
    sequence_name = ws.settings.schema + ".verification_attempts"
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SEQUENCE {}.verification_attempts").format(schema))
        conn.execute(sql.SQL("GRANT USAGE ON SEQUENCE {}.verification_attempts TO {}").format(schema, sql.Identifier(OWNER)))
        # A non-transactional sequence counts attempts even when the injected error rolls back writes.
        body = sql.SQL("""CREATE FUNCTION {}.abort_verification() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.entity='users' AND nextval({})<={} THEN
                RAISE EXCEPTION USING ERRCODE={},MESSAGE='injected transaction abort';
            END IF; RETURN NEW; END; $$;
            CREATE TRIGGER abort_verification AFTER INSERT ON {}.audit_log
            FOR EACH ROW EXECUTE FUNCTION {}.abort_verification();""").format(
            schema, sql.Literal(sequence_name), sql.Literal(fail_count), sql.Literal(state_code), schema, schema)
        conn.execute(body)
        response = ws.client.put("/me/driving-license", json=document(), headers=ws.client_headers)
        attempts = conn.execute(sql.SQL("SELECT last_value FROM {}.verification_attempts").format(schema)).fetchone()[0]
    if fail_count == 1:
        assert response.status_code == 200 and response.json()["review_version"] == 1
        assert attempts == 2 and len(user_audit(ws)) == 1
    else:
        assert response.status_code == 503 and response.json() == {"code": "TEMPORARILY_UNAVAILABLE"}
        assert attempts == 3 and user_audit(ws) == []
        assert ws.client.get("/me", headers=ws.client_headers).json()["review_version"] == 0


def test_audit_redacts_free_text_and_context_is_local(workspace):
    ws = workspace
    data, _ = submit(ws)
    secret_reason = "Please correct " + data["driving_license_id"] + " " + ws.regular["password"]
    assert decide(ws, 1, "reject", secret_reason).status_code == 200
    rows = user_audit(ws)
    serialized = json.dumps(rows)
    for secret in (data["driving_license_id"], ws.regular["password"], ws.settings.password, ws.settings.jwt_secret):
        assert secret not in serialized
    allowed = {"id", "verification_status", "review_version", "review_submitted_at", "decision_by", "decision_at", "decision_reason_present"}
    assert all(set(previous) == allowed and set(current) == allowed for _, previous, current in rows)
    assert rows[-1][2]["decision_reason_present"]
    assert ws.client.get("/me", headers=ws.client_headers).json()["decision_reason"] == secret_reason
    from app.transactions import operation, make_session_factory
    from app.verifications import submit_license
    from app.schemas import DrivingLicenseRequest
    from sqlalchemy import text
    factory = make_session_factory(ws.settings)
    try:
        with operation(factory, ws.regular_id) as session:
            submit_license(session, ws.regular_id, DrivingLicenseRequest.model_validate(document()))
            assert session.scalar(text("SELECT nullif(current_setting('app.user_event',true),'')")) is None
        with factory.kw['bind'].connect() as conn:
            assert conn.scalar(text("SELECT nullif(current_setting('app.actor_id',true),'')")) is None
            assert conn.scalar(text("SELECT nullif(current_setting('app.user_event',true),'')")) is None
    finally:
        factory.kw['bind'].dispose()
    assert user_audit(ws)[-1][0] == ws.regular_id



def test_operations_explicitly_use_read_committed_despite_connection_default(workspace, monkeypatch):
    settings_class = type(workspace.settings)
    original = settings_class.connection_kwargs

    def serializable_default(settings):
        connection = original(settings)
        connection["options"] += " -c default_transaction_isolation=serializable"
        return connection

    monkeypatch.setattr(settings_class, "connection_kwargs", serializable_default)
    schema = sql.Identifier(workspace.settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("""CREATE FUNCTION {}.check_verification_isolation() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.entity='users' AND current_setting('transaction_isolation')<>'read committed' THEN
                RAISE EXCEPTION 'Unexpected isolation level'; END IF; RETURN NEW; END; $$;
            CREATE TRIGGER check_verification_isolation BEFORE INSERT ON {}.audit_log
            FOR EACH ROW EXECUTE FUNCTION {}.check_verification_isolation();""").format(schema, schema, schema))
    assert submit(workspace)[1]["review_version"] == 1
    assert decide(workspace, 1).status_code == 200


def test_sql_permissions_checks_and_repeat_setup(workspace):
    ws = workspace
    data, _ = submit(ws)
    schema = sql.Identifier(ws.settings.schema)
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        for statement in ["UPDATE {}.users SET role='admin'", "DELETE FROM {}.users",
                          "INSERT INTO {}.audit_log(entity,entity_id,action) VALUES ('users',1,'UPDATE')"]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql.SQL(statement).format(schema))
        conn.execute("CREATE TEMP TABLE users(id bigint,role text)")
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')", (ws.regular_id,))
        conn.execute("SET search_path=pg_temp,public")
        with pytest.raises(psycopg.errors.UndefinedFunction):
            conn.execute(sql.SQL("SELECT * FROM {}.get_verification_card(%s,%s)").format(schema), (ws.regular_id, ws.regular_id))
        with pytest.raises(psycopg.errors.UndefinedFunction):
            conn.execute(sql.SQL("SELECT * FROM {}.decide_verification(%s,%s,'approve',1,NULL)").format(schema), (ws.regular_id, ws.regular_id))
    before = state(ws)
    prepare_database(ws.settings.schema, ws.settings.password)
    assert state(ws) == before
    assert card(ws)["driving_license"]["driving_license_id"] == data["driving_license_id"]
    assert decide(ws, 1).status_code == 200


def test_upgrade_from_tb03_preserves_users_rentals_audit_and_enables_documents(deployment):
    name = "verification_upgrade_" + uuid4().hex
    schema = sql.Identifier(name)
    try:
        with psycopg.connect(autocommit=True) as conn:
            with conn.transaction():
                conn.execute(sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}; SET LOCAL ROLE {}; SET LOCAL search_path={}").format(
                    schema, sql.Identifier(OWNER), sql.Identifier(OWNER), schema))
                conn.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT current_timestamp)")
                for filename in MIGRATIONS:
                    if filename == "55_retire_legacy_functions.sql":
                        break
                    if filename == "19_verifications.sql":
                        continue
                    conn.execute((ROOT / "sql" / filename).read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (filename,))
                for version, _ in FUNCTION_UPDATES:
                    conn.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (version,))
                conn.execute((ROOT / "tests/control.sql").read_text(encoding="utf-8"))
            def history():
                return [conn.execute(sql.SQL("SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM {}.{} t").format(schema, sql.Identifier(table))).fetchone()[0]
                        for table in ("users", "rentals", "audit_log")]
            before = history()
            prepare_database(name, deployment.password)
            assert history() == before
            with TestClient(create_app(replace(deployment, schema=name))) as client:
                account = account_data()
                assert client.post("/auth/register", json=account).status_code == 201
                headers = login_headers(client, account)
                result = client.put("/me/driving-license", json=document(), headers=headers)
                assert result.status_code == 200 and result.json()["review_version"] == 1
                assert client.get("/health").status_code == 200
    finally:
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(schema))
