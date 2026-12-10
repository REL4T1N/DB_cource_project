"""Final schema, retained SQL and fail-closed migration history on PostgreSQL."""
from pathlib import Path
import re
import shutil

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.database import call_function
from app.main import create_app
from scripts.manage_db import prepare_database, owner_environment
from scripts.migrate import ACL_VERSION, FUNCTION_UPDATES, MIGRATIONS
from scripts.retired_functions import RETIRED_NAMES, RETIRED_SIGNATURES
from test_runtime import runtime

ROOT = Path(__file__).resolve().parents[1]


def test_final_function_inventory_and_retained_sql(runtime):
    with psycopg.connect(**runtime.connection_kwargs()) as conn:
        rows = conn.execute('SELECT proname FROM pg_proc WHERE pronamespace=%s::regnamespace',
                            (runtime.schema,)).fetchall()
        assert {row[0] for row in rows} == {
            'prevent_odometer_decrease', 'protect_completed_rental', 'record_entity_audit',
            'verification_audit_state', 'record_verification_audit',
            'report_monthly_revenue', 'report_current_debts', 'report_analytics'}
    dropped = re.findall(r'DROP FUNCTION (.*?);',
        (ROOT / 'sql/55_retire_legacy_functions.sql').read_text(encoding='utf-8'))
    assert set(dropped) == set(RETIRED_SIGNATURES) and len(dropped) == 35
    # No hidden legacy route through the generic report caller.
    for name in RETIRED_NAMES:
        with pytest.raises(ValueError, match='Only retained SQL reports'):
            call_function(runtime, name, ())


@pytest.mark.parametrize('version', list(MIGRATIONS) + [v for v, _ in FUNCTION_UPDATES])
def test_missing_post_cutover_ledger_entry_never_replays_history(runtime, version, monkeypatch):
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
                with pytest.raises(RuntimeError, match='Incomplete post-cutover migration history'):
                    migrate()
            assert conn.execute('SELECT count(*) FROM pg_proc WHERE pronamespace=%s::regnamespace '
                                'AND proname=ANY(%s)', (runtime.schema, list(RETIRED_NAMES))).fetchone() == (0,)
        finally:
            conn.execute(sql.SQL('INSERT INTO {} (version,applied_at) VALUES (%s,%s)').format(table),
                         (version, saved))


@pytest.mark.parametrize('damage', ['empty', 'missing', 'cutover_versions'])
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
                conn.execute(sql.SQL('DELETE FROM {} WHERE version=ANY(%s)').format(table),
                             (['55_retire_legacy_functions.sql', ACL_VERSION],))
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


def test_post_cutover_guard_allows_new_migrations(runtime, monkeypatch, tmp_path):
    import scripts.migrate as runner
    sql_dir = tmp_path / 'sql'
    shutil.copytree(ROOT / 'sql', sql_dir)
    (sql_dir / '57_future.sql').write_text('CREATE TABLE after_cutover(id integer);', encoding='utf-8')
    monkeypatch.setattr(runner, 'SQL', sql_dir)
    monkeypatch.setattr(runner, 'MIGRATIONS', (*runner.MIGRATIONS, '57_future.sql'))
    monkeypatch.setenv('PGOPTIONS', owner_environment(runtime.schema)['PGOPTIONS'])
    try:
        runner.migrate()
        runner.migrate()
        with psycopg.connect(**runtime.connection_kwargs()) as conn:
            assert conn.execute('SELECT to_regclass(%s)',
                                (runtime.schema + '.after_cutover',)).fetchone()[0] is not None
    finally:
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL('DROP TABLE IF EXISTS {}.after_cutover').format(sql.Identifier(runtime.schema)))
            conn.execute(sql.SQL("DELETE FROM {}.schema_migrations WHERE version='57_future.sql'")
                         .format(sql.Identifier(runtime.schema)))
