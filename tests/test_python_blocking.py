"""ORM blocking: commit failures, identity refresh and audit context lifetime."""
import psycopg
from psycopg import sql
import pytest
from sqlalchemy import text
from dataclasses import replace
from uuid import uuid4

from app.administration import Administration
from app.client_blocking import set_client_block
from app.errors import ApiError
from app.orm import User
from app.schemas import UnblockClientRequest
from app.transactions import make_session_factory, operation
from test_administration import deployment, workspace
from test_blocking_api import block, unblock, profile, state
from test_verifications import user_audit
from scripts.manage_db import OWNER, ROOT, prepare_database
from scripts.legacy_schema import FUNCTION_UPDATES, MIGRATIONS


@pytest.mark.parametrize('blocked', [True, False])
def test_block_commit_failure_rolls_back_state_and_audit(workspace, blocked):
    ws = workspace
    if not blocked:
        assert block(ws, 0).status_code == 200
    version = 0 if blocked else 1
    call = block if blocked else unblock
    before = state(ws)
    schema = sql.Identifier(ws.settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("""CREATE FUNCTION {}.fail_block_commit() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION USING ERRCODE='XX000',
            MESSAGE='private block commit diagnostics'; END $$;
            CREATE CONSTRAINT TRIGGER fail_block_commit AFTER INSERT ON {}.audit_log
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {}.fail_block_commit();
            """).format(schema, schema, schema))
        try:
            response = call(ws, version)
            assert response.status_code == 500 and response.json() == {'code': 'INTERNAL_ERROR'}
            assert state(ws) == before
        finally:
            conn.execute(sql.SQL('DROP TRIGGER fail_block_commit ON {}.audit_log; '
                                 'DROP FUNCTION {}.fail_block_commit()').format(schema, schema))
    count = len(user_audit(ws))
    assert call(ws, version).status_code == 200
    assert len(user_audit(ws)) == count + 1


@pytest.mark.parametrize('blocked', [True, False])
def test_block_event_is_local_after_commit_and_rollback(workspace, blocked):
    ws = workspace
    if not blocked:
        assert block(ws, 0).status_code == 200
    version = 0 if blocked else 1
    reason = 'Profile-only reason' if blocked else None
    count = len(user_audit(ws))
    factory = make_session_factory(ws.settings)
    try:
        for fail in (True, False):
            before = state(ws)
            try:
                with operation(factory, ws.admin_id) as session:
                    set_client_block(session, ws.admin_id, ws.regular_id, version, blocked, reason)
                    assert session.scalar(text("SELECT nullif(current_setting('app.user_event',true),'')")) is None
                    if fail:
                        raise RuntimeError('rollback probe')
            except RuntimeError:
                assert fail and state(ws) == before
            with factory.begin() as session:
                assert session.scalar(text("SELECT nullif(current_setting('app.user_event',true),'')")) is None
                assert session.scalar(text("SELECT nullif(current_setting('app.actor_id',true),'')")) is None
                session.execute(text(f'UPDATE {ws.settings.schema}.users SET review_version=review_version '
                                     'WHERE id=:id'), {'id': ws.regular_id})
            assert len(user_audit(ws)) == count + (0 if fail else 1)
    finally:
        factory.kw['bind'].dispose()


def test_lock_refreshes_a_preloaded_user_before_version_check(workspace):
    ws = workspace
    factory = make_session_factory(ws.settings)
    try:
        with pytest.raises(ApiError) as error:
            with operation(factory, ws.admin_id) as session:
                cached = session.get(User, ws.regular_id)
                assert cached.review_version == 0
                assert block(ws, 0).status_code == 200
                set_client_block(session, ws.admin_id, ws.regular_id, 0, False, None)
        assert (error.value.status_code, error.value.code) == (409, 'REVIEW_CHANGED')
        assert profile(ws)['review_version'] == 1 and len(user_audit(ws)) == 1
    finally:
        factory.kw['bind'].dispose()


@pytest.mark.parametrize('version,blocked,reason', [
    (None, True, 'Reason'), (-1, True, 'Reason'), (0, None, 'Reason'),
    (0, True, ''), (0, False, 'Extra'),
])
def test_service_rejects_invalid_review_parameters(workspace, version, blocked, reason):
    ws = workspace
    before = state(ws)
    with pytest.raises(ApiError) as error:
        with operation(ws.client.app.state.administration.session_factory, ws.admin_id) as session:
            set_client_block(session, ws.admin_id, ws.regular_id, version, blocked, reason)
    assert (error.value.status_code, error.value.code) == (422, 'INVALID_REVIEW')
    assert state(ws) == before


def test_upgrade_blocked_client_from_acl46_preserves_history_and_revokes_legacy(deployment):
    name = 'blocking_upgrade_' + uuid4().hex
    schema = sql.Identifier(name)
    settings = replace(deployment, schema=name)
    factory = make_session_factory(settings)
    try:
        with psycopg.connect(autocommit=True) as conn:
            with conn.transaction():
                conn.execute(sql.SQL('CREATE SCHEMA {} AUTHORIZATION {}; SET LOCAL ROLE {}; '
                                     'SET LOCAL search_path={}').format(
                    schema, sql.Identifier(OWNER), sql.Identifier(OWNER), schema))
                conn.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY, '
                             'applied_at timestamptz NOT NULL DEFAULT current_timestamp)')
                for filename in MIGRATIONS:
                    if filename == "55_retire_legacy_functions.sql":
                        break
                    if filename == '47_client_blocking_orm.sql':
                        continue
                    conn.execute((ROOT / 'sql' / filename).read_text(encoding='utf-8'))
                    conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (filename,))
                for version, _ in FUNCTION_UPDATES:
                    conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (version,))
                conn.execute((ROOT / 'tests/control.sql').read_text(encoding='utf-8'))
                admin_id = conn.execute("""INSERT INTO users(full_name,birth_date,phone,email,
                    password_hash,role,verification_status) VALUES ('Upgrade admin','1990-01-01',
                    '+79000000011','upgradeadmin@example.test','$argon2id$unused','admin',NULL)
                    RETURNING id""").fetchone()[0]
                conn.execute((ROOT / 'sql/46_backend_roles.sql').read_text(encoding='utf-8'))
                conn.execute("INSERT INTO schema_migrations(version) VALUES ('46_backend_roles.sql')")
            with psycopg.connect(**settings.connection_kwargs()) as old_backend:
                old_backend.execute(sql.SQL('SELECT * FROM {}.set_client_block(%s,1,0,true,%s)').format(schema),
                                    (admin_id, 'Original block reason'))

            def snapshot():
                return [conn.execute(sql.SQL('SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM {}.{} t')
                    .format(schema, sql.Identifier(table))).fetchone()[0]
                    for table in ('users', 'rentals', 'audit_log')]

            before = snapshot()
            prepare_database(name, settings.password)
            assert snapshot() == before
            result = Administration(settings, factory).set_block(admin_id, 1,
                UnblockClientRequest(expected_version=1), blocked=False)
            assert result['verification_status'] == 'pending' and result['review_version'] == 2
            assert conn.execute(sql.SQL("SELECT count(*) FROM {}.audit_log WHERE entity='users' "
                                        'AND entity_id=1').format(schema)).fetchone() == (2,)
            after = snapshot()
            for _ in range(2):
                prepare_database(name, settings.password)
                assert snapshot() == after
                with psycopg.connect(**settings.connection_kwargs()) as backend:
                    assert backend.execute('SELECT to_regprocedure(%s)', (name + '.set_client_block(bigint,bigint,integer,boolean,text)',)).fetchone()[0] is None
    finally:
        factory.kw['bind'].dispose()
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(schema))
