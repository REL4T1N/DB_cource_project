"""Final schema, retained SQL and fail-closed migration history on PostgreSQL."""

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.database import call_function
from app.main import create_app
from scripts.manage_db import prepare_database, owner_environment
from scripts.migrate import ACL_VERSION, BASELINE_VERSION
from scripts.retired_functions import RETIRED_NAMES
from scripts.db import ROOT, SQL
from test_runtime import runtime


def test_packaged_sql_has_no_historical_chain():
    assert not list(SQL.glob('*.sql'))
    assert {path.name for path in SQL.iterdir() if path.is_dir()} == {
        'baseline', 'migrations', 'permissions', 'analytics'}
    assert not (ROOT / 'scripts/legacy_schema.py').exists()



def test_final_function_inventory_and_retained_sql(runtime):
    with psycopg.connect(**runtime.connection_kwargs()) as conn:
        rows = conn.execute('SELECT proname FROM pg_proc WHERE pronamespace=%s::regnamespace',
                            (runtime.schema,)).fetchall()
        assert {row[0] for row in rows} == {
            'prevent_odometer_decrease', 'protect_completed_rental', 'record_entity_audit',
            'verification_audit_state', 'record_verification_audit',
            'report_monthly_revenue', 'report_current_debts', 'report_analytics'}
    # No hidden legacy route through the generic report caller.
    for name in RETIRED_NAMES:
        with pytest.raises(ValueError, match='Only retained SQL reports'):
            call_function(runtime, name, ())


@pytest.mark.parametrize('version', [BASELINE_VERSION, ACL_VERSION])
def test_missing_baseline_ledger_entry_never_replays_history(runtime, version, monkeypatch):
    from scripts.migrate import migrate
    table = sql.Identifier(runtime.schema, 'schema_migrations')
    with psycopg.connect(autocommit=True) as conn:
        saved = conn.execute(sql.SQL('DELETE FROM {} WHERE version=%s RETURNING applied_at')
                             .format(table), (version,)).fetchone()[0]
        try:
            with TestClient(create_app(runtime)) as client:
                assert client.get('/health').status_code == 503
            monkeypatch.setenv('PGOPTIONS', owner_environment(runtime.schema)['PGOPTIONS'])
            for _ in range(2):
                with pytest.raises(RuntimeError, match='Incomplete baseline migration history'):
                    migrate()
            assert conn.execute('SELECT count(*) FROM pg_proc WHERE pronamespace=%s::regnamespace '
                                'AND proname=ANY(%s)', (runtime.schema, list(RETIRED_NAMES))).fetchone() == (0,)
        finally:
            conn.execute(sql.SQL('INSERT INTO {} (version,applied_at) VALUES (%s,%s)').format(table),
                         (version, saved))


@pytest.mark.parametrize('damage', ['empty', 'missing', 'acl_version'])
def test_destroyed_ledger_does_not_restore_retired_functions(runtime, damage, monkeypatch):
    from scripts.migrate import migrate
    table = sql.Identifier(runtime.schema, 'schema_migrations')
    saved_table = sql.Identifier(runtime.schema, 'saved_migrations')
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL('CREATE TABLE {} AS TABLE {}').format(saved_table, table))
        try:
            if damage == 'missing':
                conn.execute(sql.SQL('DROP TABLE {}').format(table))
            elif damage == 'empty':
                conn.execute(sql.SQL('DELETE FROM {}').format(table))
            else:
                conn.execute(sql.SQL('DELETE FROM {} WHERE version=%s').format(table), (ACL_VERSION,))
            monkeypatch.setenv('PGOPTIONS', owner_environment(runtime.schema)['PGOPTIONS'])
            with pytest.raises(RuntimeError, match='migration history'):
                migrate()
            assert conn.execute('SELECT count(*) FROM pg_proc WHERE pronamespace=%s::regnamespace '
                                'AND proname=ANY(%s)', (runtime.schema, list(RETIRED_NAMES))).fetchone() == (0,)
        finally:
            if damage == 'missing':
                conn.execute(sql.SQL('ALTER TABLE {} RENAME TO schema_migrations').format(saved_table))
                conn.execute(sql.SQL('ALTER TABLE {} OWNER TO carsharing_owner').format(table))
            else:
                conn.execute(sql.SQL('DELETE FROM {}; INSERT INTO {} SELECT * FROM {}; DROP TABLE {}')
                             .format(table, table, saved_table, saved_table))
    monkeypatch.delenv('PGOPTIONS')
    prepare_database(runtime.schema, runtime.password)


def test_readiness_rejects_recreated_legacy_function(runtime):
    routine = sql.Identifier(runtime.schema, 'register_client')
    with psycopg.connect(autocommit=True) as conn, TestClient(create_app(runtime)) as client:
        conn.execute(sql.SQL("CREATE FUNCTION {}() RETURNS integer LANGUAGE sql AS 'SELECT 1'").format(routine))
        try:
            assert client.get('/health').status_code == 503
        finally:
            conn.execute(sql.SQL('DROP FUNCTION {}()').format(routine))
        assert client.get('/health').status_code == 200


def test_unknown_version_cannot_enable_old_history_fallback(runtime, monkeypatch):
    import scripts.migrate as runner
    monkeypatch.setenv('PGOPTIONS', owner_environment(runtime.schema)['PGOPTIONS'])
    with psycopg.connect(autocommit=True) as conn:
        conn.execute("INSERT INTO schema_migrations(version) VALUES ('57_future.sql')")
        try:
            for _ in range(2):
                with pytest.raises(runner.MigrationStateError, match='Unknown migration history'):
                    runner.migrate()
            with TestClient(create_app(runtime)) as client:
                assert client.get('/health').status_code == 503
        finally:
            conn.execute("DELETE FROM schema_migrations WHERE version='57_future.sql'")
