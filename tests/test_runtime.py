"""TB01: HTTP readiness and deployment against a real, isolated PostgreSQL schema."""
from dataclasses import replace
import os
import secrets
import subprocess
import sys
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.config import ConfigurationError, Settings
from app.main import create_app
from scripts.manage_db import BACKEND, OWNER, prepare_database, seed_demo
from scripts.migrate import ACL_VERSION


@pytest.fixture(scope="module")
def runtime():
    schema = "runtime_test_" + uuid4().hex
    password = secrets.token_urlsafe(32)
    with pytest.MonkeyPatch.context() as env:
        env.delenv("PGOPTIONS", raising=False)
        prepare_database(schema, password)
        settings = Settings(
            host=os.environ.get("PGHOST", "localhost"),
            port=int(os.environ.get("PGPORT", "5432")),
            database=os.environ["PGDATABASE"], user=BACKEND,
            password=password, schema=schema, jwt_secret=secrets.token_urlsafe(32),
        )
        try:
            yield settings
        finally:
            with psycopg.connect(autocommit=True) as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_swagger_and_ready_health_use_backend_login(runtime):
    with TestClient(create_app(runtime)) as client:
        assert client.get("/docs").status_code == 200
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/health").status_code == 200
        operation = client.get("/openapi.json").json()["paths"]["/health"]["get"]
        assert set(operation["responses"]) >= {"200", "503"}
    with psycopg.connect(**runtime.connection_kwargs()) as conn:
        assert conn.execute("SELECT current_user").fetchone()[0] == BACKEND
        assert conn.execute("SHOW server_version_num").fetchone()[0].startswith("16")


@pytest.mark.parametrize("override", [
    {"schema": "missing_schema"},
    {"port": 1},
    {"database": "missing_database"},
])
def test_unavailable_database_or_schema_is_sanitized_503(runtime, override, caplog):
    with TestClient(create_app(replace(runtime, **override))) as client:
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"code": "TEMPORARILY_UNAVAILABLE"}
    assert runtime.password not in response.text + caplog.text
    assert runtime.jwt_secret not in response.text + caplog.text


@pytest.mark.parametrize('version', ['11_indexes.sql', '43_orm_accounts.sql', '45_verification_audit.sql', '47_client_blocking_orm.sql', '49_fleet_orm.sql', '51_offers_orm.sql', '53_operation_reads_orm.sql', '55_retire_legacy_functions.sql', ACL_VERSION])
def test_missing_migration_and_revoked_readiness_acl_are_not_ready(runtime, version):
    table = sql.Identifier(runtime.schema, "schema_migrations")
    with psycopg.connect(autocommit=True) as admin, TestClient(create_app(runtime)) as client:
        admin.execute(sql.SQL("DELETE FROM {} WHERE version=%s").format(table), (version,))
        try:
            assert client.get("/health").status_code == 503
        finally:
            admin.execute(sql.SQL("INSERT INTO {} (version) VALUES (%s)").format(table), (version,))
        admin.execute(sql.SQL("REVOKE SELECT (version) ON {} FROM carsharing_api").format(table))
        try:
            assert client.get("/health").status_code == 503
        finally:
            admin.execute(sql.SQL("GRANT SELECT (version) ON {} TO carsharing_api").format(table))
        assert client.get("/health").status_code == 200


def test_runtime_role_owns_nothing_and_cannot_escalate_or_write_audit(runtime):
    with psycopg.connect(**runtime.connection_kwargs(), autocommit=True) as conn:
        assert conn.execute("""SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls
            FROM pg_roles WHERE rolname=current_user""").fetchone() == (False,) * 5
        assert not conn.execute("SELECT pg_has_role(current_user,%s,'MEMBER')", (OWNER,)).fetchone()[0]
        assert conn.execute("""SELECT r.rolname FROM pg_namespace n JOIN pg_roles r ON r.oid=n.nspowner
            WHERE n.nspname=%s""", (runtime.schema,)).fetchone()[0] == OWNER
        assert not conn.execute("""SELECT EXISTS(SELECT FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner
            WHERE c.relnamespace=%s::regnamespace AND r.rolname=current_user)""",
            (runtime.schema,)).fetchone()[0]
        legacy = conn.execute("""SELECT count(*), bool_or(has_function_privilege(current_user,p.oid,'EXECUTE'))
            FROM pg_proc p WHERE pronamespace=%s::regnamespace
              AND proname IN ('start_rental','finish_rental','retry_payment','open_maintenance','close_maintenance','set_client_block')""",
            (runtime.schema,)).fetchone()
        assert legacy == (0, None)
        commands = [
            "INSERT INTO users(full_name,birth_date,phone,email,password_hash,role) "
            "VALUES ('forged','1990-01-01','+79001112233','forged@example.test','forged','admin')",
            "INSERT INTO users(full_name,birth_date,phone,email,password_hash,verification_status) "
            "VALUES ('forged','1990-01-01','+79001112233','forged@example.test','forged','verified')",
            "UPDATE users SET role='admin'", "UPDATE vehicles SET commissioned_at=now()",
            "DELETE FROM rentals", "DELETE FROM payments", "DELETE FROM maintenance",
            "INSERT INTO audit_log DEFAULT VALUES", "DELETE FROM audit_log",
            "UPDATE lock_users SET role='admin'", "UPDATE payment_simulator_config SET decline=true",
            "DELETE FROM users",
            "SELECT applied_at FROM schema_migrations",
            "CREATE TABLE forbidden(id integer)", "SET ROLE carsharing_owner",
        ]
        for command in commands:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(command)


def test_repeat_setup_preserves_data_ownership_and_final_acl(runtime):
    with psycopg.connect(autocommit=True) as admin:
        table = sql.Identifier(runtime.schema, "services")
        saved = admin.execute(sql.SQL("INSERT INTO {}(name,price) VALUES ('Runtime seat',80) RETURNING id").format(table)).fetchone()[0]
        versions = admin.execute(sql.SQL("SELECT version FROM {}.schema_migrations ORDER BY version").format(
            sql.Identifier(runtime.schema))).fetchall()
        prepare_database(runtime.schema, runtime.password)
        assert admin.execute(sql.SQL("SELECT id,price FROM {} WHERE name='Runtime seat'").format(table)).fetchone() == (saved, 80)
        assert admin.execute(sql.SQL("SELECT version FROM {}.schema_migrations ORDER BY version").format(
            sql.Identifier(runtime.schema))).fetchall() == versions
        owners = admin.execute("""SELECT DISTINCT r.rolname FROM pg_class c
            JOIN pg_roles r ON r.oid=c.relowner WHERE c.relnamespace=%s::regnamespace""",
            (runtime.schema,)).fetchall()
        assert owners == [(OWNER,)]
    with TestClient(create_app(runtime)) as client:
        assert client.get("/health").status_code == 200


def test_new_owner_functions_do_not_gain_public_execute(runtime):
    function = sql.Identifier(runtime.schema, "private_runtime_helper")
    with psycopg.connect(autocommit=True) as admin:
        with admin.transaction():
            admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(OWNER)))
            admin.execute(sql.SQL("CREATE FUNCTION {}() RETURNS integer LANGUAGE sql AS 'SELECT 1'").format(function))
        with psycopg.connect(**runtime.connection_kwargs()) as backend:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                backend.execute(sql.SQL("SELECT {}()").format(function))


def test_demo_seed_only_once_and_repeat_migration_preserves_history(runtime):
    schema = "runtime_seed_" + uuid4().hex
    try:
        prepare_database(schema, runtime.password)
        seed_demo(schema)
        with psycopg.connect(autocommit=True) as admin:
            count_query = sql.SQL("""SELECT (SELECT count(*) FROM {}.rentals WHERE status='completed'),
                (SELECT count(*) FROM {}.payments), (SELECT count(*) FROM {}.maintenance)""").format(
                    *[sql.Identifier(schema)] * 3)
            before = admin.execute(count_query).fetchone()
            assert before[0] == 1000
            env = dict(os.environ, DB_SCHEMA=schema)
            retry = subprocess.run([sys.executable, "-m", "scripts.manage_db", "seed-demo"],
                                   env=env, capture_output=True, text=True)
            assert retry.returncode == 1
            assert "empty migrated database" in retry.stderr
            assert runtime.password not in retry.stdout + retry.stderr
            assert admin.execute(count_query).fetchone() == before
            prepare_database(schema, runtime.password)
            assert admin.execute(count_query).fetchone() == before
        with TestClient(create_app(replace(runtime, schema=schema))) as client:
            assert client.get("/health").status_code == 200
    finally:
        with psycopg.connect(autocommit=True) as admin:
            admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


def test_missing_configuration_stops_factory_without_secret_values(monkeypatch):
    for key in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SCHEMA", "JWT_SECRET"):
        monkeypatch.delenv(key, raising=False)
    secret = secrets.token_urlsafe(32)
    monkeypatch.setenv("DB_PASSWORD", secret)
    with pytest.raises(ConfigurationError, match="Missing required settings:.*DB_HOST") as error:
        create_app()
    assert secret not in str(error.value)


@pytest.mark.parametrize("key,value", [
    ("DB_PORT", "70000"), ("DB_PORT", "port-with-secret"),
    ("DB_SCHEMA", "public"), ("DB_SCHEMA", "pg_catalog"),
    ("DB_SCHEMA", "space and sql"), ("TOKEN_TTL_SECONDS", "0"),
])
def test_invalid_configuration_names_field_without_echoing_value(monkeypatch, key, value):
    for name in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SCHEMA", "JWT_SECRET"):
        monkeypatch.setenv(name, "carsharing")
    monkeypatch.setenv(key, value)
    with pytest.raises(ConfigurationError, match=key) as error:
        create_app()
    assert value not in str(error.value)
