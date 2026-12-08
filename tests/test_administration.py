"""TB03: real operator CLI, restricted HTTP role, queue filtering and pagination."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
import secrets
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.config import Settings
from app.main import create_app
from app.schemas import RegisterRequest
from app.security import verify_password
from cli_terminal import run_admin_cli
from scripts.create_admin import provision_admin
from scripts.manage_db import BACKEND, prepare_database


def account_data(**changes):
    return {"full_name": "Test administrator", "birth_date": "1990-04-12",
            "email": uuid4().hex + "@example.test", "phone": "+7901" + f"{secrets.randbelow(10**7):07d}",
            "password": secrets.token_urlsafe(24), **changes}


def operator():
    return os.environ.get("PGUSER", "postgres"), os.environ.get("PGPASSWORD", "")


@pytest.fixture
def deployment(monkeypatch):
    monkeypatch.delenv("PGOPTIONS", raising=False)
    schema = "administration_test_" + uuid4().hex
    password = secrets.token_urlsafe(32)
    prepare_database(schema, password)
    settings = Settings(host=os.environ.get("PGHOST", "localhost"),
                        port=int(os.environ.get("PGPORT", "5432")), database=os.environ["PGDATABASE"],
                        user=BACKEND, password=password, schema=schema, jwt_secret=secrets.token_urlsafe(64))
    try:
        yield settings
    finally:
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def login_headers(client, account):
    response = client.post("/auth/login", json={"email": account["email"], "password": account["password"]})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["access_token"]}


@pytest.fixture
def workspace(deployment):
    admin = account_data()
    admin_id = provision_admin(deployment, RegisterRequest.model_validate(admin), *operator())["id"]
    with TestClient(create_app(deployment)) as client:
        regular = account_data(full_name="Client")
        regular_id = client.post("/auth/register", json=regular).json()["id"]
        yield SimpleNamespace(settings=deployment, client=client, admin=admin, admin_id=admin_id,
                              headers=login_headers(client, admin), regular=regular, regular_id=regular_id,
                              client_headers=login_headers(client, regular))


def snapshot_user(settings, user_id):
    with psycopg.connect(autocommit=True) as conn:
        return conn.execute(sql.SQL("SELECT to_jsonb(u) FROM {}.users u WHERE id=%s").format(
            sql.Identifier(settings.schema)), (user_id,)).fetchone()[0]


def test_real_cli_creates_admin_with_hidden_passwords_then_login_and_queue(deployment):
    account = account_data(full_name="  Queue administrator  ",
                           email="  ADMIN." + uuid4().hex + "@EXAMPLE.TEST  ",
                           phone="+7 (901) 123-45-67", password="  Keep these spaces 123!  ")
    user, password = operator()
    password = password or secrets.token_urlsafe(32)  # Test Compose uses trust on its private network.
    status, transcript, hidden = run_admin_cli(deployment, account, user, password)
    assert status == 0 and "Administrator created" in transcript
    assert hidden == [True, True, True]
    for secret in (account["password"], password, deployment.password, deployment.jwt_secret):
        assert secret not in transcript
    with TestClient(create_app(deployment)) as client:
        headers = login_headers(client, account)
        profile = client.get("/me", headers=headers).json()
        assert profile["role"] == "admin" and profile["verification_status"] is None
        assert profile["next_action"] == "admin_workspace"
        assert profile["full_name"] == "Queue administrator" and profile["phone"] == "+79011234567"
        response = client.get("/admin/verifications", headers=headers)
        assert response.status_code == 200
        assert response.json() == {"items": [], "limit": 20, "offset": 0, "total": 0}
    saved = snapshot_user(deployment, profile["id"])
    assert saved["password_hash"].startswith("$argon2id$")
    assert verify_password(account["password"], saved["password_hash"])
    assert saved["password_hash"] not in transcript


def test_repeated_cli_preserves_existing_admin_password_and_data(workspace):
    previous = snapshot_user(workspace.settings, workspace.admin_id)
    changed = {**workspace.admin, "full_name": "Changed name", "birth_date": "1995-01-01",
               "email": " " + workspace.admin["email"].upper() + " ", "password": secrets.token_urlsafe(24)}
    status, transcript, _ = run_admin_cli(workspace.settings, changed, *operator())
    assert status == 0 and "already exists" in transcript and "password preserved" in transcript
    assert snapshot_user(workspace.settings, workspace.admin_id) == previous
    assert login_headers(workspace.client, workspace.admin)
    response = workspace.client.post("/auth/login", json={"email": changed["email"], "password": changed["password"]})
    assert response.status_code == 401


@pytest.mark.parametrize("conflict", ["client-email", "client-phone", "other-admin-phone", "admin-email-other-phone"])
def test_cli_conflicts_never_promote_or_change_existing_accounts(workspace, conflict):
    before_admin = snapshot_user(workspace.settings, workspace.admin_id)
    before_client = snapshot_user(workspace.settings, workspace.regular_id)
    changes = {"client-email": {"email": workspace.regular["email"]},
               "client-phone": {"phone": workspace.regular["phone"]},
               "other-admin-phone": {"phone": workspace.admin["phone"]},
               "admin-email-other-phone": {"email": workspace.admin["email"]}}[conflict]
    account = account_data(**changes)
    status, transcript, _ = run_admin_cli(workspace.settings, account, *operator())
    assert status == 1 and "Account conflict" in transcript
    assert account["password"] not in transcript
    assert snapshot_user(workspace.settings, workspace.admin_id) == before_admin
    assert snapshot_user(workspace.settings, workspace.regular_id) == before_client
    assert login_headers(workspace.client, workspace.regular)


@pytest.mark.parametrize("field,value", [("birth_date", "3000-01-01"), ("phone", "not-a-phone"),
                                         ("email", "invalid"), ("password", "pw-secret")])
def test_cli_uses_same_input_rules_without_echoing_password(deployment, field, value):
    account = account_data(**{field: value})
    status, transcript, hidden = run_admin_cli(deployment, account, *operator(), expect_operator=False)
    assert status == 2 and "Invalid account fields: " + field in transcript
    assert account["password"] not in transcript
    assert hidden == [True, True]


def test_cli_password_confirmation_and_terminal_requirement(deployment):
    import subprocess
    import sys

    account = account_data()
    status, transcript, hidden = run_admin_cli(deployment, account, *operator(),
                                             confirmation="different confirmation", expect_operator=False)
    assert status == 2 and "do not match" in transcript and hidden == [True, True]
    assert account["password"] not in transcript and "different confirmation" not in transcript
    response = subprocess.run([sys.executable, "-m", "scripts.create_admin"], input="sensitive piped value",
                              capture_output=True, text=True)
    assert response.returncode == 2 and "interactive terminal" in response.stderr
    assert "sensitive piped value" not in response.stdout + response.stderr


def test_runtime_credentials_cannot_run_privileged_command(workspace):
    account = account_data()
    status, transcript, hidden = run_admin_cli(workspace.settings, account,
                                             BACKEND, workspace.settings.password)
    assert status == 1 and "check operator credentials" in transcript and hidden == [True, True, True]
    assert workspace.settings.password not in transcript and account["password"] not in transcript
    with psycopg.connect(autocommit=True) as conn:
        assert conn.execute(sql.SQL("SELECT count(*) FROM {}.users WHERE email=%s").format(
            sql.Identifier(workspace.settings.schema)), (account["email"],)).fetchone()[0] == 0


def test_guest_and_client_cannot_access_administrative_queue(workspace):
    assert workspace.client.get("/admin/verifications").status_code == 401
    response = workspace.client.get("/admin/verifications", headers=workspace.client_headers)
    assert response.status_code == 403 and response.json() == {"code": "FORBIDDEN"}
    assert workspace.client.post("/auth/register", json={**account_data(), "role": "admin"}).status_code == 422


def submitted(workspace, status="pending", *, when=None, document=True, timestamp=True, user_id=None):
    when = when or datetime(2026, 1, 1, tzinfo=timezone.utc)
    if user_id is None:
        response = workspace.client.post("/auth/register", json=account_data(full_name="Client for review"))
        assert response.status_code == 201
        user_id = response.json()["id"]
    schema = sql.Identifier(workspace.settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("UPDATE {}.users SET verification_status=%s,review_version=1,review_submitted_at=%s WHERE id=%s").format(schema),
                     (status, when if timestamp else None, user_id))
        if document:
            conn.execute(sql.SQL("INSERT INTO {}.driving_licenses(user_id,driving_license_id,issue_date,expiration_date) "
                                 "VALUES (%s,%s,current_date-1,current_date+1)").format(schema), (user_id, "LICENSE-" + uuid4().hex))
    return user_id


def test_queue_only_submitted_clients_stable_pages_and_totals(workspace):
    same = datetime(2026, 1, 1, tzinfo=timezone.utc)
    first = submitted(workspace, when=same)
    second = submitted(workspace, when=same)
    third = submitted(workspace, when=same + timedelta(hours=1))
    submitted(workspace, document=False)
    submitted(workspace, timestamp=False)
    submitted(workspace, status="verified")
    response = workspace.client.get("/admin/verifications?limit=2", headers=workspace.headers)
    assert response.status_code == 200
    assert response.json()["total"] == 3 and response.json()["limit"] == 2
    assert [item["id"] for item in response.json()["items"]] == [first, second]
    page = workspace.client.get("/admin/verifications?limit=2&offset=2", headers=workspace.headers).json()
    assert page["total"] == 3 and [item["id"] for item in page["items"]] == [third]
    empty = workspace.client.get("/admin/verifications?offset=100", headers=workspace.headers).json()
    assert empty == {"items": [], "total": 3, "limit": 20, "offset": 100}
    for item in response.json()["items"]:
        assert set(item) == {"id", "full_name", "birth_date", "verification_status", "review_version", "review_submitted_at"}
        assert item["review_submitted_at"].endswith("+03:00")
    assert "password" not in response.text and "LICENSE-" not in response.text


@pytest.mark.parametrize("status", ["pending", "verified", "rejected", "blocked"])
def test_queue_filters_each_verification_status(workspace, status):
    expected = submitted(workspace, status=status)
    if status != "pending":
        submitted(workspace, status="pending")
    response = workspace.client.get("/admin/verifications", params={"status": status}, headers=workspace.headers)
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert [item["id"] for item in response.json()["items"]] == [expected]


@pytest.mark.parametrize("sort", ["id", "-id", "review_submitted_at", "-review_submitted_at"])
def test_allowed_queue_sort_orders(workspace, sort):
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    first = submitted(workspace, when=base + timedelta(days=1))
    second = submitted(workspace, when=base)
    expected = {"id": [first, second], "-id": [second, first],
                "review_submitted_at": [second, first], "-review_submitted_at": [first, second]}[sort]
    response = workspace.client.get("/admin/verifications", params={"sort": sort}, headers=workspace.headers)
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == expected


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "limit=1.0", "limit=true", "offset=-1",
                                   "offset=0.5", "offset=9223372036854775808", "status=all",
                                   "sort=password_hash", "actor_id=1", "user_id=1", "unknown=value"])
def test_invalid_filters_sorts_or_authority_parameters_are_422(workspace, query):
    response = workspace.client.get("/admin/verifications?" + query, headers=workspace.headers)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_queue_rechecks_role_after_token_issue(workspace):
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("UPDATE {}.users SET role='client',verification_status='pending' WHERE id=%s").format(
            sql.Identifier(workspace.settings.schema)), (workspace.admin_id,))
    response = workspace.client.get("/admin/verifications", headers=workspace.headers)
    assert response.status_code == 403 and response.json() == {"code": "FORBIDDEN"}


def test_private_provisioning_and_sql_queue_role_checks(workspace):
    schema = sql.Identifier(workspace.settings.schema)
    with psycopg.connect(**workspace.settings.connection_kwargs(), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql.SQL("SELECT * FROM {}.provision_admin('x','1990-01-01','+79011234567','x@example.test','$argon2id$x')").format(schema))
        conn.execute("CREATE TEMP TABLE users(id bigint,role text)")
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')", (workspace.regular_id,))
        conn.execute("SET search_path=pg_temp,public")
        with pytest.raises(psycopg.errors.RaiseException, match="FORBIDDEN"):
            conn.execute(sql.SQL("SELECT * FROM {}.list_verifications(%s,'pending',20,0,'id')").format(schema), (workspace.regular_id,))
        with pytest.raises(psycopg.errors.RaiseException, match="INVALID_QUERY"):
            conn.execute(sql.SQL("SELECT * FROM {}.list_verifications(%s,'pending',20,0,'password_hash')").format(schema), (workspace.admin_id,))
        assert conn.execute(sql.SQL("SELECT total FROM {}.list_verifications(%s,'pending',20,0,'id')").format(schema),
                            (workspace.admin_id,)).fetchone()[0] == 0


def test_repeat_setup_preserves_admin_queue_and_privilege_boundaries(workspace):
    expected = submitted(workspace)
    before = snapshot_user(workspace.settings, workspace.admin_id)
    prepare_database(workspace.settings.schema, workspace.settings.password)
    assert snapshot_user(workspace.settings, workspace.admin_id) == before
    response = workspace.client.get("/admin/verifications", headers=workspace.headers)
    assert response.status_code == 200 and response.json()["items"][0]["id"] == expected
    with psycopg.connect(**workspace.settings.connection_kwargs()) as conn:
        assert not conn.execute("SELECT has_function_privilege(current_user,%s,'EXECUTE')",
            (workspace.settings.schema + ".provision_admin(text,date,text,text,text)",)).fetchone()[0]


def test_concurrent_provisioning_preserves_the_winning_admin_password(deployment):
    account = account_data()
    contenders = [account, {**account, "password": secrets.token_urlsafe(24)}]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda data: provision_admin(deployment, RegisterRequest.model_validate(data), *operator()), contenders))
    assert sorted(result["created"] for result in results) == [False, True]
    assert results[0]["id"] == results[1]["id"]
    stored = snapshot_user(deployment, results[0]["id"])
    winner = next(data for data, result in zip(contenders, results) if result["created"])
    loser = next(data for data, result in zip(contenders, results) if not result["created"])
    assert verify_password(winner["password"], stored["password_hash"])
    assert not verify_password(loser["password"], stored["password_hash"])


def test_provisioning_technical_error_rolls_back_without_disclosure(deployment):
    account = account_data()
    schema = sql.Identifier(deployment.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("""CREATE FUNCTION {}.fail_provision() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='sensitive operator diagnostics'; END; $$;
            CREATE TRIGGER fail_provision AFTER INSERT ON {}.users
            FOR EACH ROW EXECUTE FUNCTION {}.fail_provision();""").format(schema, schema, schema))
        status, transcript, _ = run_admin_cli(deployment, account, *operator())
        assert status == 1 and "check operator credentials" in transcript
        assert account["password"] not in transcript and "sensitive operator diagnostics" not in transcript
        assert conn.execute(sql.SQL("SELECT count(*) FROM {}.users WHERE email=%s").format(schema),
                            (account["email"],)).fetchone()[0] == 0
