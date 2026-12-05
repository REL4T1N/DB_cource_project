"""TB02: real HTTP/SQL account flow, concurrent registration and privilege boundaries."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from itertools import count
import os
import secrets
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient
import jwt
import psycopg
from psycopg import sql
import pytest

from app.config import Settings
from app.main import create_app
from app.security import verify_password
from scripts.manage_db import BACKEND, OWNER, ROOT, prepare_database
from scripts.migrate import FUNCTION_UPDATES, MIGRATIONS


_phones = count(100)
PASSWORD = "A course password 123!"


def payload(**changes):
    return {"full_name": "Анна Петрова", "birth_date": "2001-04-12",
            "phone": f"+7999{next(_phones):07d}", "email": f"{uuid4().hex}@example.test",
            "password": PASSWORD, **changes}


@pytest.fixture(scope="module")
def auth_settings():
    schema = "auth_test_" + uuid4().hex
    with pytest.MonkeyPatch.context() as env:
        env.delenv("PGOPTIONS", raising=False)
        password = secrets.token_urlsafe(32)
        prepare_database(schema, password)
        settings = Settings(host=os.environ.get("PGHOST", "localhost"),
                            port=int(os.environ.get("PGPORT", "5432")),
                            database=os.environ["PGDATABASE"], user=BACKEND, password=password,
                            schema=schema, jwt_secret=secrets.token_urlsafe(64))
        try:
            yield settings
        finally:
            with psycopg.connect(autocommit=True) as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def client(auth_settings):
    with TestClient(create_app(auth_settings)) as client:
        yield client


def register(client, data=None):
    data = data or payload()
    response = client.post("/auth/register", json=data)
    assert response.status_code == 201, response.text
    return data, response.json()["id"]


def login(client, data):
    response = client.post("/auth/login", json={"email": data["email"], "password": data["password"]})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_registration_login_profile_normalization_and_hashes(client, auth_settings, caplog):
    data = payload(full_name="  Анна Петрова  ", email=f"  ANNA.{uuid4().hex}@EXAMPLE.TEST  ",
                   phone="+7 (999) 555-12-34", password="  Never trim this 123!  ")
    response = client.post("/auth/register", json=data)
    assert response.status_code == 201
    created = response.json()
    assert created == {"id": created["id"], "role": "client", "verification_status": "pending",
                       "next_action": "login"}
    token = login(client, data)
    claims = jwt.decode(token, auth_settings.jwt_secret, algorithms=["HS256"])
    assert set(claims) == {"sub", "iat", "exp"}
    assert claims["sub"] == str(created["id"])
    assert claims["exp"] - claims["iat"] == 3600
    profile = client.get("/me", headers=auth(token))
    assert profile.status_code == 200
    profile_data = profile.json()
    assert profile_data["id"] == created["id"]
    assert profile_data["full_name"] == "Анна Петрова"
    assert profile_data["email"] == data["email"].strip().lower()
    assert profile_data["phone"] == "+79995551234"
    assert profile_data["next_action"] == "submit_license"
    assert profile_data["review_version"] == 0
    for field in ("review_submitted_at", "decision_by", "decision_at", "decision_reason"):
        assert profile_data[field] is None
    assert profile_data["has_driving_license"] is False
    with psycopg.connect(autocommit=True) as admin:
        stored = admin.execute(sql.SQL("SELECT password_hash FROM {}.users WHERE id=%s").format(
            sql.Identifier(auth_settings.schema)), (created["id"],)).fetchone()[0]
    assert stored.startswith("$argon2id$") and verify_password(data["password"], stored)
    assert not verify_password(data["password"].strip(), stored)
    for secret in (data["password"], stored, auth_settings.password, auth_settings.jwt_secret):
        assert secret not in response.text + profile.text + caplog.text
    assert token not in profile.text + caplog.text


@pytest.mark.parametrize("extra", [{"role": "admin"}, {"verification_status": "verified"},
                                    {"user_id": 1}, {"id": 1}, {"password_hash": "forged"}])
def test_registration_rejects_unexpected_authority_fields(client, auth_settings, extra):
    data = payload(**extra)
    response = client.post("/auth/register", json=data)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert data["password"] not in response.text
    with psycopg.connect(autocommit=True) as admin:
        assert admin.execute(sql.SQL("SELECT count(*) FROM {}.users WHERE email=%s").format(
            sql.Identifier(auth_settings.schema)), (data["email"],)).fetchone()[0] == 0


@pytest.mark.parametrize("field,value", [
    ("full_name", " \t "), ("full_name", 123),
    ("birth_date", "3000-01-01"), ("birth_date", "2000-02-30"),
    ("birth_date", "20010101"), ("birth_date", 978307200), ("birth_date", True),
    ("email", "not-an-email"), ("email", "user@localhost"), ("email", 12),
    ("phone", "89995551234"), ("phone", "+09995551234"), ("phone", "+7999abc1234"),
    ("phone", "+1234567"), ("phone", "+1234567890123456"), ("phone", True),
    ("password", "pw-secret"), ("password", "x" * 129), ("password", 123456789012),
])
def test_strict_registration_validation_has_no_input_echo(client, field, value):
    data = payload(**{field: value})
    response = client.post("/auth/register", json=data)
    assert response.status_code == 422
    error = response.json()
    assert error["code"] == "VALIDATION_ERROR"
    assert any(item["loc"] == ["body", field] for item in error["errors"])
    assert all("input" not in item and "ctx" not in item for item in error["errors"])
    if isinstance(data["password"], str):
        assert data["password"] not in response.text


@pytest.mark.parametrize("password", ["x" * 12, "x" * 128])
def test_password_length_boundaries_and_individual_salts(client, auth_settings, password):
    first, first_id = register(client, payload(password=password))
    _, second_id = register(client, payload(password=password))
    assert login(client, first)
    with psycopg.connect(autocommit=True) as admin:
        hashes = admin.execute(sql.SQL("SELECT password_hash FROM {}.users WHERE id=ANY(%s) ORDER BY id").format(
            sql.Identifier(auth_settings.schema)), ([first_id, second_id],)).fetchall()
    assert hashes[0][0] != hashes[1][0]


@pytest.mark.parametrize("duplicate", ["email", "phone"])
def test_duplicate_normalized_account_is_conflict(client, duplicate):
    original, _ = register(client)
    change = original[duplicate]
    if duplicate == "email":
        change = " " + change.upper() + " "
    else:
        change = change[:2] + " (" + change[2:5] + ") " + change[5:]
    response = client.post("/auth/register", json=payload(**{duplicate: change}))
    assert response.status_code == 409
    assert response.json() == {"code": "ACCOUNT_EXISTS"}


def test_two_simultaneous_registrations_one_account(client, auth_settings):
    email = f"race.{uuid4().hex}@example.test"
    barrier = Barrier(2)

    def attempt(number):
        data = payload(email=email if number == 0 else " " + email.upper() + " ")
        barrier.wait(timeout=10)
        return client.post("/auth/register", json=data)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert sorted(result.status_code for result in results) == [201, 409]
    assert next(result for result in results if result.status_code == 409).json() == {"code": "ACCOUNT_EXISTS"}
    with psycopg.connect(autocommit=True) as admin:
        assert admin.execute(sql.SQL("SELECT count(*) FROM {}.users WHERE email=%s").format(
            sql.Identifier(auth_settings.schema)), (email,)).fetchone()[0] == 1


def test_unknown_email_wrong_password_and_invalid_stored_hash_same_failure(client, auth_settings, caplog):
    data, user_id = register(client)
    attempts = [payload(), {**data, "password": "wrong-password"}]
    responses = [client.post("/auth/login", json={"email": item["email"], "password": item["password"]})
                 for item in attempts]
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("UPDATE {}.users SET password_hash='legacy-fixture' WHERE id=%s").format(
            sql.Identifier(auth_settings.schema)), (user_id,))
    responses.append(client.post("/auth/login", json={"email": data["email"], "password": data["password"]}))
    for response in responses:
        assert response.status_code == 401
        assert response.json() == {"code": "INVALID_CREDENTIALS"}
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert data["password"] not in response.text + caplog.text


@pytest.mark.parametrize("endpoint", ["/auth/register", "/auth/login"])
def test_malformed_json_and_extra_login_fields_do_not_echo_password(client, endpoint):
    secret = "private validation password 123"
    response = client.post(endpoint, content='{"password":"' + secret + '","email":',
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 422 and response.json()["code"] == "VALIDATION_ERROR"
    assert secret not in response.text
    response = client.post("/auth/login", json={"email": "anna@example.test", "password": secret,
                                               "role": "admin"})
    assert response.status_code == 422 and secret not in response.text


@pytest.mark.parametrize("authorization", [None, "Basic fake", "Bearer", "Bearer malformed.jwt.token"])
def test_missing_or_malformed_bearer_is_401(client, authorization):
    headers = {} if authorization is None else {"Authorization": authorization}
    response = client.get("/me", headers=headers)
    assert response.status_code == 401
    assert response.json() == {"code": "INVALID_TOKEN"}
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("mode", ["expired", "wrong-key", "none", "hs384", "missing-exp", "missing-iat",
                                  "missing-sub", "large-sub", "negative-sub", "numeric-sub", "float-exp",
                                  "future-iat", "nonexistent-user"])
def test_invalid_or_unusable_jwt_cannot_open_profile(client, auth_settings, mode):
    now = int(datetime.now(timezone.utc).timestamp())
    claims = {"sub": "1", "iat": now - 60, "exp": now + 60}
    key = auth_settings.jwt_secret
    algorithm = "HS256"
    if mode == "expired":
        claims["exp"] = now - 1
    elif mode == "wrong-key":
        key = secrets.token_urlsafe(32)
    elif mode == "none":
        key, algorithm = None, "none"
    elif mode == "hs384":
        algorithm = "HS384"
    elif mode.startswith("missing-"):
        del claims[mode.removeprefix("missing-")]
    elif mode == "large-sub":
        claims["sub"] = str(2**63)
    elif mode == "negative-sub":
        claims["sub"] = "-1"
    elif mode == "numeric-sub":
        claims["sub"] = 1
    elif mode == "float-exp":
        claims["exp"] = float(now + 60)
    elif mode == "future-iat":
        claims["iat"] = now + 30
    elif mode == "nonexistent-user":
        claims["sub"] = str(2**63 - 1)
    token = jwt.encode(claims, key, algorithm=algorithm)
    response = client.get("/me", headers=auth(token))
    assert response.status_code == 401
    assert response.json() == {"code": "INVALID_TOKEN"}
    assert token not in response.text


def test_token_cannot_be_tampered_or_used_after_user_deleted(client, auth_settings):
    data, user_id = register(client)
    token = login(client, data)
    pieces = token.split(".")
    pieces[1] = ("a" if pieces[1][0] != "a" else "b") + pieces[1][1:]
    assert client.get("/me", headers=auth(".".join(pieces))).status_code == 401
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("DELETE FROM {}.users WHERE id=%s").format(sql.Identifier(auth_settings.schema)), (user_id,))
    assert client.get("/me", headers=auth(token)).status_code == 401


def test_same_token_uses_current_database_identity_and_status(client, auth_settings):
    data, user_id = register(client)
    token = login(client, data)
    with psycopg.connect(autocommit=True) as admin:
        for status, action in [("verified", "choose_vehicle"), ("rejected", "correct_license"),
                               ("blocked", "contact_admin"), ("pending", "submit_license")]:
            admin.execute(sql.SQL("UPDATE {}.users SET verification_status=%s,decision_reason='Review reason' WHERE id=%s").format(
                sql.Identifier(auth_settings.schema)), (status, user_id))
            response = client.get("/me", headers=auth(token))
            assert response.status_code == 200
            profile = response.json()
            assert profile["verification_status"] == status and profile["next_action"] == action
            assert profile["decision_reason"] == "Review reason"
        admin.execute(sql.SQL("INSERT INTO {}.driving_licenses(user_id,driving_license_id,issue_date,expiration_date) "
                              "VALUES (%s,%s,current_date-1,current_date+1)").format(sql.Identifier(auth_settings.schema)),
                      (user_id, uuid4().hex))
        assert client.get("/me", headers=auth(token)).json()["next_action"] == "wait_for_review"
        admin.execute(sql.SQL("UPDATE {}.users SET role='admin',verification_status=NULL WHERE id=%s").format(
            sql.Identifier(auth_settings.schema)), (user_id,))
    profile = client.get("/me", headers=auth(token)).json()
    assert profile["role"] == "admin" and profile["verification_status"] is None
    assert profile["next_action"] == "admin_workspace"


def test_cannot_select_another_profile_using_request_data(client, auth_settings):
    data, user_id = register(client)
    _, other_id = register(client)
    token = login(client, data)
    headers = {**auth(token), "X-User-Id": str(other_id), "X-Role": "admin"}
    response = client.get("/me", headers=headers)
    assert response.json()["id"] == user_id
    assert response.json()["role"] == "client"
    assert client.get(f"/me?user_id={other_id}", headers=auth(token)).status_code == 422
    now = int(datetime.now(timezone.utc).timestamp())
    extra_claims = jwt.encode({"sub": str(user_id), "iat": now, "exp": now + 60,
                              "role": "admin", "user_id": other_id}, auth_settings.jwt_secret, algorithm="HS256")
    profile = client.get("/me", headers=auth(extra_claims)).json()
    assert profile["id"] == user_id and profile["role"] == "client"


def test_token_ttl_configuration_and_openapi(client, auth_settings):
    data, _ = register(client)
    with TestClient(create_app(replace(auth_settings, token_ttl_seconds=90))) as short_client:
        response = short_client.post("/auth/login", json={"email": data["email"], "password": data["password"]})
    assert response.json()["expires_in"] == 90
    claims = jwt.decode(response.json()["access_token"], auth_settings.jwt_secret, algorithms=["HS256"])
    assert claims["exp"] - claims["iat"] == 90
    openapi = client.get("/openapi.json").json()
    assert openapi["components"]["securitySchemes"]["BearerAuth"] == {
        "type": "http", "description": "Вставьте access_token из POST /auth/login", "scheme": "bearer"}
    assert openapi["paths"]["/me"]["get"]["security"] == [{"BearerAuth": []}]
    assert openapi["components"]["schemas"]["RegisterRequest"]["additionalProperties"] is False
    assert openapi["components"]["schemas"]["RegisterRequest"]["properties"]["password"]["writeOnly"] is True


def test_registration_failure_rolls_back_without_sql_or_password_in_response(client, auth_settings, caplog):
    data = payload()
    schema = sql.Identifier(auth_settings.schema)
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("""CREATE FUNCTION {}.fail_registration() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='sensitive database diagnostics'; END; $$;
            CREATE TRIGGER fail_registration AFTER INSERT ON {}.users
            FOR EACH ROW EXECUTE FUNCTION {}.fail_registration();""").format(schema, schema, schema))
        try:
            response = client.post("/auth/register", json=data)
            assert response.status_code == 500
            assert response.json() == {"code": "INTERNAL_ERROR"}
            assert admin.execute(sql.SQL("SELECT count(*) FROM {}.users WHERE email=%s").format(schema),
                                 (data["email"],)).fetchone()[0] == 0
            assert "sensitive database diagnostics" not in response.text + caplog.text
            assert data["password"] not in response.text + caplog.text
        finally:
            admin.execute(sql.SQL("DROP TRIGGER fail_registration ON {}.users; DROP FUNCTION {}.fail_registration();").format(schema, schema))
    assert client.post("/auth/register", json=data).status_code == 201


def test_api_database_failure_is_generic_500(auth_settings):
    with TestClient(create_app(replace(auth_settings, port=1))) as failed_client:
        response = failed_client.post("/auth/login", json={"email": "anna@example.test", "password": PASSWORD})
    assert response.status_code == 500 and response.json() == {"code": "INTERNAL_ERROR"}
    assert auth_settings.password not in response.text


def test_account_functions_are_narrow_and_ignore_temp_objects(client, auth_settings):
    data, user_id = register(client)
    schema = sql.Identifier(auth_settings.schema)
    with psycopg.connect(**auth_settings.connection_kwargs(), autocommit=True) as backend:
        for command in ["SELECT password_hash FROM {}.users", "UPDATE {}.users SET role='admin'",
                        "INSERT INTO {}.users(full_name) VALUES ('Forbidden')"]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                backend.execute(sql.SQL(command).format(schema))
        backend.execute("CREATE TEMP TABLE users(id bigint,email text,password_hash text,role text)")
        backend.execute("INSERT INTO pg_temp.users VALUES (999,'fake@example.test','forged','admin')")
        backend.execute("SET search_path=pg_temp,public")
        actual = backend.execute(sql.SQL("SELECT * FROM {}.get_user_profile(%s)").format(schema), (user_id,)).fetchone()
        assert actual[0] == user_id and actual[5] == "client"
        credentials = backend.execute(sql.SQL("SELECT * FROM {}.find_account_credentials(%s)").format(schema), (data["email"],)).fetchone()
        assert credentials[0] == user_id and verify_password(data["password"], credentials[1])
        assert backend.execute(sql.SQL("SELECT * FROM {}.find_account_credentials('fake@example.test')").format(schema)).fetchone() is None
        metadata = backend.execute("""SELECT bool_and(p.prosecdef AND p.proconfig IS NOT NULL
            AND NOT EXISTS (SELECT FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                            WHERE a.grantee=0 AND a.privilege_type='EXECUTE'))
            FROM pg_proc p WHERE p.pronamespace=%s::regnamespace
            AND p.proname IN ('register_client','find_account_credentials','get_user_profile')""",
            (auth_settings.schema,)).fetchone()[0]
        assert metadata


def test_upgrade_tb01_and_repeat_acl_preserve_history_and_accounts(auth_settings):
    schema_name = "auth_upgrade_" + uuid4().hex
    schema = sql.Identifier(schema_name)
    try:
        with psycopg.connect(autocommit=True) as admin:
            with admin.transaction():
                admin.execute(sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}; SET LOCAL ROLE {}; SET LOCAL search_path={};").format(
                    schema, sql.Identifier(OWNER), sql.Identifier(OWNER), schema))
                admin.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT current_timestamp)")
                for filename in MIGRATIONS:
                    if filename == "15_accounts.sql":
                        continue
                    admin.execute((ROOT / "sql" / filename).read_text(encoding="utf-8"))
                    admin.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (filename,))
                for version, _ in FUNCTION_UPDATES:
                    admin.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (version,))
                admin.execute((ROOT / "tests/control.sql").read_text(encoding="utf-8"))
            history = admin.execute(sql.SQL("SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM {}.rentals r").format(schema)).fetchone()[0]
            original_users = admin.execute(sql.SQL("SELECT jsonb_agg(to_jsonb(u) ORDER BY id) FROM {}.users u").format(schema)).fetchone()[0]
            prepare_database(schema_name, auth_settings.password)
            assert admin.execute(sql.SQL("SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM {}.rentals r").format(schema)).fetchone()[0] == history
            assert admin.execute(sql.SQL("SELECT jsonb_agg(to_jsonb(u) ORDER BY id) FROM {}.users u").format(schema)).fetchone()[0] == original_users
            with TestClient(create_app(replace(auth_settings, schema=schema_name))) as upgrade_client:
                data, user_id = register(upgrade_client)
                token = login(upgrade_client, data)
                prepare_database(schema_name, auth_settings.password)
                response = upgrade_client.get("/me", headers=auth(token))
                assert response.status_code == 200 and response.json()["id"] == user_id
                assert upgrade_client.get("/health").status_code == 200
    finally:
        with psycopg.connect(autocommit=True) as admin:
            admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(schema))
