"""Phase 1: account cutover, commit failures and anonymous transaction context."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.accounts import Accounts
from app.errors import ApiError
from app.main import create_app
from app.schemas import RegisterRequest
from app.security import hash_password, verify_password
from app.transactions import anonymous_operation, make_session_factory, operation
from scripts.create_admin import provision_admin
from scripts.manage_db import OWNER, ROOT, prepare_database
from scripts.migrate import ACL_VERSION, FUNCTION_UPDATES, MIGRATIONS
from test_administration import account_data, operator
from test_auth import auth, auth_settings, login, payload, register


@pytest.fixture
def client(auth_settings):
    with TestClient(create_app(auth_settings)) as client:
        yield client


def test_registration_and_operator_do_not_create_user_audit(client, auth_settings):
    _, client_id = register(client)
    account = account_data()
    admin_id = provision_admin(auth_settings, RegisterRequest.model_validate(account), *operator())['id']
    with psycopg.connect() as conn:
        assert conn.execute(sql.SQL("SELECT count(*) FROM {}.audit_log WHERE entity='users' "
                                   "AND entity_id=ANY(%s)").format(sql.Identifier(auth_settings.schema)),
                            ([client_id, admin_id],)).fetchone() == (0,)


@pytest.mark.parametrize('command', ['register', 'admin'])
def test_commit_failure_does_not_return_or_persist_account(client, auth_settings, command):
    data = account_data()
    schema = sql.Identifier(auth_settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("""CREATE FUNCTION {}.fail_account_commit() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
                RAISE EXCEPTION USING ERRCODE='XX000', MESSAGE='private commit diagnostics';
            END $$;
            CREATE CONSTRAINT TRIGGER fail_account_commit AFTER INSERT ON {}.users
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            EXECUTE FUNCTION {}.fail_account_commit();""").format(schema, schema, schema))
        try:
            if command == 'register':
                response = client.post('/auth/register', json=data)
                assert response.status_code == 500
                assert response.json() == {'code': 'INTERNAL_ERROR'}
            else:
                with pytest.raises(DBAPIError):
                    provision_admin(auth_settings, RegisterRequest.model_validate(data), *operator())
            assert conn.execute(sql.SQL('SELECT count(*) FROM {}.users WHERE email=%s').format(schema),
                                (data['email'],)).fetchone() == (0,)
        finally:
            conn.execute(sql.SQL('DROP TRIGGER fail_account_commit ON {}.users; '
                                 'DROP FUNCTION {}.fail_account_commit()').format(schema, schema))
    if command == 'register':
        register(client, data)
    else:
        assert provision_admin(auth_settings, RegisterRequest.model_validate(data), *operator())['created']


def test_anonymous_transaction_has_no_actor_and_protected_boundary_stays_strict(auth_settings):
    factory = make_session_factory(auth_settings)
    try:
        with operation(factory, 123) as session:
            connection_id = session.scalar(text('SELECT pg_backend_pid()'))
        with anonymous_operation(factory) as session:
            assert session.scalar(text('SELECT pg_backend_pid()')) == connection_id
            assert session.scalar(text("SELECT nullif(current_setting('app.actor_id',true),'')")) is None
            assert session.scalar(text('SHOW transaction_isolation')) == 'read committed'
        for invalid in [None, 0, -1, True, '123', 2**63]:
            with pytest.raises(ValueError, match='actor_id'):
                with operation(factory, invalid):
                    pytest.fail('Unauthenticated actor accepted')
        with operation(factory, 456) as session:
            assert session.scalar(text("SELECT current_setting('app.actor_id')")) == '456'
        with factory.kw['bind'].connect() as conn:
            assert conn.scalar(text("SELECT nullif(current_setting('app.actor_id',true),'')")) is None
    finally:
        factory.kw['bind'].dispose()


def test_service_preserves_postgresql_space_and_unicode_normalization(auth_settings):
    factory = make_session_factory(auth_settings)
    try:
        accounts = Accounts(auth_settings, factory)
        data = payload()
        # Bypass HTTP normalization as the old Accounts service allowed. btrim
        # removes ASCII spaces; Python strip would also discard these NBSPs.
        request = SimpleNamespace(full_name=' \u00a0Анна\u00a0 ', birth_date=date(2001, 4, 12),
                                  phone=data['phone'], email=' ' + data['email'].upper() + ' ')
        result = accounts.register(request, hash_password(data['password']))
        profile = accounts.profile(result['id'])
        assert profile['full_name'] == '\u00a0Анна\u00a0'
        assert profile['email'] == data['email']
        assert accounts.credentials(' ' + data['email'].upper() + ' ')['id'] == result['id']
    finally:
        factory.kw['bind'].dispose()


def test_operator_uses_orm_even_when_legacy_provision_function_cannot_run(auth_settings):
    schema = sql.Identifier(auth_settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        # Rename rather than drop: SQL dependencies and history remain intact.
        conn.execute(sql.SQL('ALTER FUNCTION {}.provision_admin(text,date,text,text,text) '
                             'RENAME TO retired_provision_admin').format(schema))
        try:
            data = account_data()
            result = provision_admin(auth_settings, RegisterRequest.model_validate(data), *operator())
            assert result['created']
        finally:
            conn.execute(sql.SQL('ALTER FUNCTION {}.retired_provision_admin(text,date,text,text,text) '
                                 'RENAME TO provision_admin').format(schema))


@pytest.mark.parametrize('shared', ['email', 'phone'])
def test_registration_races_operator_without_promoting_client(client, auth_settings, shared):
    regular = payload()
    admin = account_data(**{shared: regular[shared]})
    barrier = Barrier(2)

    def register_client():
        barrier.wait(timeout=10)
        return client.post('/auth/register', json=regular)

    def create_admin():
        barrier.wait(timeout=10)
        try:
            return provision_admin(auth_settings, RegisterRequest.model_validate(admin), *operator())
        except ApiError as error:
            assert error.code == 'ACCOUNT_EXISTS'
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        regular_future = pool.submit(register_client)
        admin_future = pool.submit(create_admin)
        response, created_admin = regular_future.result(timeout=15), admin_future.result(timeout=15)
    if response.status_code == 201:
        assert created_admin is None
        winner, role = regular, 'client'
    else:
        assert response.status_code == 409 and response.json() == {'code': 'ACCOUNT_EXISTS'}
        assert created_admin['created']
        winner, role = admin, 'admin'
    token = login(client, winner)
    assert client.get('/me', headers=auth(token)).json()['role'] == role
    with psycopg.connect() as conn:
        rows = conn.execute(sql.SQL('SELECT role,password_hash FROM {}.users WHERE {}=%s').format(
            sql.Identifier(auth_settings.schema), sql.Identifier(shared)), (regular[shared],)).fetchall()
        assert len(rows) == 1 and rows[0][0] == role
        assert verify_password(winner['password'], rows[0][1])


def test_upgrade_populated_v42_and_two_repeats_preserve_data_and_final_acl(auth_settings):
    name = 'accounts_upgrade_' + uuid4().hex
    schema = sql.Identifier(name)
    legacy_acl = ['13_roles.sql', '14_runtime_roles.sql', '16_account_roles.sql',
                  '18_administration_roles.sql', '20_verification_roles.sql',
                  '22_rental_catalog_roles.sql', '24_revenue_report_roles.sql',
                  '26_maintenance_roles.sql', '28_current_debts_roles.sql',
                  '30_client_blocking_roles.sql', '32_brand_model_roles.sql',
                  '34_vehicle_roles.sql', '36_offer_roles.sql', '38_promocode_roles.sql',
                  '40_analytics_roles.sql', '42_operation_roles.sql']
    settings = replace(auth_settings, schema=name)
    try:
        with psycopg.connect(autocommit=True) as conn:
            with conn.transaction():
                conn.execute(sql.SQL('CREATE SCHEMA {} AUTHORIZATION {}; SET LOCAL ROLE {}; '
                                     'SET LOCAL search_path={}').format(
                    schema, sql.Identifier(OWNER), sql.Identifier(OWNER), schema))
                conn.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY, '
                             'applied_at timestamptz NOT NULL DEFAULT current_timestamp)')
                for filename in MIGRATIONS:
                    if filename == '43_orm_accounts.sql':
                        continue
                    conn.execute((ROOT / 'sql' / filename).read_text(encoding='utf-8'))
                    conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (filename,))
                for version, _ in FUNCTION_UPDATES:
                    conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (version,))
                conn.execute((ROOT / 'tests/control.sql').read_text(encoding='utf-8'))
                for filename in legacy_acl:
                    conn.execute((ROOT / 'sql' / filename).read_text(encoding='utf-8'))
            snapshot = sql.SQL("""SELECT jsonb_object_agg(t, rows) FROM (
                SELECT 'users' t, jsonb_agg(to_jsonb(u) ORDER BY id) rows FROM {}.users u
                UNION ALL SELECT 'rentals',jsonb_agg(to_jsonb(r) ORDER BY id) FROM {}.rentals r
                UNION ALL SELECT 'audit',jsonb_agg(to_jsonb(a) ORDER BY id) FROM {}.audit_log a
                UNION ALL SELECT 'migrations',jsonb_agg(to_jsonb(m) ORDER BY version)
                    FROM {}.schema_migrations m WHERE version NOT IN ('43_orm_accounts.sql',%s)
            ) snapshots""").format(schema, schema, schema, schema)
            before = conn.execute(snapshot, (ACL_VERSION,)).fetchone()[0]
            for _ in range(3):  # Initial upgrade, followed by two preparations.
                prepare_database(name, settings.password)
                assert conn.execute(snapshot, (ACL_VERSION,)).fetchone()[0] == before
                with psycopg.connect(**settings.connection_kwargs()) as backend:
                    assert not backend.execute('SELECT has_function_privilege(current_user,%s,\'EXECUTE\')',
                        (name + '.register_client(text,date,text,text,text)',)).fetchone()[0]
                    assert backend.execute('SELECT has_column_privilege(current_user,%s,\'email\',\'INSERT\')',
                                           (name + '.users',)).fetchone()[0]
                    assert not backend.execute('SELECT has_column_privilege(current_user,%s,\'role\',\'INSERT\')',
                                               (name + '.users',)).fetchone()[0]
            with TestClient(create_app(settings)) as upgraded:
                data, user_id = register(upgraded)
                assert upgraded.get('/me', headers=auth(login(upgraded, data))).json()['id'] == user_id
                assert upgraded.get('/health').status_code == 200
    finally:
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(schema))


@pytest.mark.parametrize('state,failures,attempts', [
    ('40001', 1, 2), ('40P01', 1, 2),
    ('40001', 99, 3), ('40P01', 99, 3),
    ('23505', 99, 1),  # An unexpected unique constraint stays a technical error.
])
def test_anonymous_retries_whole_transaction_after_commit_conflict(
        orm_database, state, failures, attempts):
    factory, settings = orm_database
    # Sequence values survive rollback, exposing exactly how many whole
    # transactions reached the deferred trigger at COMMIT.
    with factory.begin() as session:
        session.execute(text(f'SET LOCAL search_path={settings.schema},pg_catalog,pg_temp'))
        session.execute(text(f"""CREATE SEQUENCE account_retry_probe;
            CREATE FUNCTION account_commit_conflict() RETURNS trigger LANGUAGE plpgsql
            SET search_path = {settings.schema}, pg_temp AS $$ BEGIN
                IF nextval('account_retry_probe') <= {failures} THEN
                    RAISE EXCEPTION USING ERRCODE='{state}', MESSAGE='injected conflict',
                        CONSTRAINT='unexpected_account_unique';
                END IF;
                RETURN NEW;
            END $$;
            CREATE CONSTRAINT TRIGGER account_commit_conflict AFTER INSERT ON users
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            EXECUTE FUNCTION account_commit_conflict();"""))
    accounts = Accounts(settings, factory)
    data = payload()
    request = RegisterRequest.model_validate(data)
    password_hash = hash_password(data['password'])
    if failures == 1:
        result = accounts.register(request, password_hash)
        assert accounts.profile(result['id'])['email'] == data['email']
    elif state == '23505':
        with pytest.raises(DBAPIError):
            accounts.register(request, password_hash)
    else:
        with pytest.raises(ApiError) as error:
            accounts.register(request, password_hash)
        assert (error.value.status_code, error.value.code) == (503, 'TEMPORARILY_UNAVAILABLE')
    with factory.begin() as session:
        assert session.scalar(text(f'SELECT last_value FROM {settings.schema}.account_retry_probe')) == attempts
        assert session.scalar(text('SELECT count(*) FROM users WHERE email=:email'),
                              {'email': data['email']}) == (1 if failures == 1 else 0)
