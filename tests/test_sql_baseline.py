"""Phase 1: baseline installation, independent equivalence and stage recovery."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.database import is_ready
from app.main import create_app
from scripts.manage_db import OWNER, owner_environment, prepare_database
import scripts.migrate as runner
from schema_catalog import catalog
from test_runtime import runtime

REFERENCE = Path(__file__).parent / 'reference_55_56'


@pytest.fixture
def empty_schema(runtime, monkeypatch):
    name = 'baseline_test_' + uuid4().hex
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL('CREATE SCHEMA {} AUTHORIZATION {}').format(
            sql.Identifier(name), sql.Identifier(OWNER)))
        monkeypatch.setenv('PGOPTIONS', owner_environment(name)['PGOPTIONS'])
        try:
            yield replace(runtime, schema=name)
        finally:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(name)))


def test_baseline_matches_independent_catalog(runtime):
    expected = json.loads((REFERENCE / 'catalog.json').read_text())
    with psycopg.connect() as conn:
        actual = catalog(conn, runtime.schema)
    actual['constraints'] = [r for r in actual['constraints']
                             if r[1] not in {runner.SCHEMA_MARKER, runner.ACL_MARKER, runner.HISTORY_MARKER}]
    # Эталон 55/56 остаётся неизменным. В новой схеме расстояние есть только в представлениях.
    expected['columns'] = [r for r in expected['columns'] if (r[0], r[2]) != ('rentals', 'distance_km')]
    for row in expected['functions']:
        if row[0] == 'record_entity_audit':
            row[2] = row[2].replace("'end_km','distance_km','start_fuel'", "'end_km','start_fuel'")
    expected['column_acl'] = [r for r in expected['column_acl'] if r[:2] != ['rentals', 'distance_km']]
    for row in expected['constraints']:
        if row[:2] == ['rentals', 'rentals_check']:
            row[3] = row[3].replace('distance_km, ', '').replace(' AND (distance_km = (end_km - start_km))', '')
    for row in expected['views']:
        if row[0] == 'v_rental_details':
            row[1] = row[1].replace('r.distance_km,', '(r.end_km - r.start_km) AS distance_km,')
    for section in expected:
        assert actual[section] == expected[section], section


def test_real_setup_command_only_records_new_versions_and_repeats(empty_schema, monkeypatch):
    monkeypatch.delenv('PGOPTIONS')
    env = dict(os.environ, DB_SCHEMA=empty_schema.schema, API_DB_PASSWORD=empty_schema.password)
    for attempt in range(3):
        result = subprocess.run([sys.executable, '-m', 'scripts.manage_db', 'migrate'],
                                env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        with psycopg.connect() as conn:
            conn.execute(sql.SQL('SET search_path={}').format(sql.Identifier(empty_schema.schema)))
            rows = conn.execute('SELECT version,applied_at FROM schema_migrations ORDER BY version').fetchall()
            assert {r[0] for r in rows} == {runner.BASELINE_VERSION, runner.ACL_VERSION,
                                           *(v for v, _ in runner.MIGRATIONS)}
            if attempt == 0:
                original = rows
                conn.execute('UPDATE payment_simulator_config SET decline=true')
            else:
                assert rows == original
                assert conn.execute('SELECT decline FROM payment_simulator_config').fetchone() == (True,)
    with TestClient(create_app(empty_schema)) as client:
        assert client.get('/health').status_code == 200


def test_ddl_failure_rolls_back_whole_schema(empty_schema, tmp_path, monkeypatch):
    shutil.copytree(runner.SQL / 'baseline', tmp_path / 'baseline')
    (tmp_path / 'baseline/04_views.sql').write_text('SELECT 1/0;')
    monkeypatch.setattr(runner, 'SQL', tmp_path)
    shutil.copytree(Path(__file__).parents[1] / 'sql/migrations', tmp_path / 'migrations')
    shutil.copytree(Path(__file__).parents[1] / 'sql/permissions', tmp_path / 'permissions')
    monkeypatch.setattr(runner, 'BASELINE_DIGEST', runner.baseline_checksum())
    with pytest.raises(psycopg.errors.DivisionByZero):
        runner.migrate()
    with psycopg.connect() as conn:
        assert runner.database_state(conn, empty_schema.schema) == 'empty'
    assert not is_ready(empty_schema)


def test_creation_never_executes_retired_ddl(empty_schema, tmp_path, monkeypatch):
    # No historical files exist in the source visible to the schema installer.
    shutil.copytree(runner.SQL / 'baseline', tmp_path / 'baseline')
    shutil.copytree(runner.SQL / 'migrations', tmp_path / 'migrations')
    shutil.copytree(runner.SQL / 'permissions', tmp_path / 'permissions')
    monkeypatch.setattr(runner, 'SQL', tmp_path)
    suffix = uuid4().hex
    name = 'watch_' + suffix
    with psycopg.connect(options='', autocommit=True) as conn:
        conn.execute(sql.SQL('CREATE TABLE public.{}(name text)').format(sql.Identifier(name)))
        conn.execute(sql.SQL("""CREATE FUNCTION public.{}() RETURNS event_trigger
            LANGUAGE plpgsql SECURITY DEFINER AS $body$ BEGIN
            INSERT INTO public.{} SELECT p.proname FROM pg_event_trigger_ddl_commands() d
            JOIN pg_proc p ON d.classid='pg_proc'::regclass AND p.oid=d.objid
            WHERE d.command_tag='CREATE FUNCTION' AND p.pronamespace={}::regnamespace;
            END $body$""").format(sql.Identifier(name), sql.Identifier(name), sql.Literal(empty_schema.schema)))
        conn.execute(sql.SQL('CREATE EVENT TRIGGER {} ON ddl_command_end EXECUTE FUNCTION public.{}()')
                     .format(sql.Identifier(name), sql.Identifier(name)))
        try:
            runner.migrate()
            names = [r[0] for r in conn.execute(sql.SQL('SELECT name FROM public.{}').format(sql.Identifier(name)))]
            assert len(names) == 8
            assert not set(names).intersection(runner.RETIRED_NAMES)
        finally:
            conn.execute(sql.SQL('DROP EVENT TRIGGER {}; DROP FUNCTION public.{}(); DROP TABLE public.{}')
                         .format(*[sql.Identifier(name)] * 3))


def test_acl_failure_is_not_ready_and_can_resume(empty_schema, tmp_path, monkeypatch):
    runner.migrate()
    assert not is_ready(empty_schema)
    failed_acl = tmp_path / 'bad_acl.sql'
    failed_acl.write_text("GRANT SELECT(version) ON schema_migrations TO carsharing_api; SELECT 1/0;")
    original_acl = runner.ACL_FILE
    original_releases = runner.ACL_RELEASES
    monkeypatch.setattr(runner, 'ACL_FILE', str(failed_acl))
    monkeypatch.setattr(runner, 'ACL_RELEASES', (*original_releases[:-1], (runner.ACL_VERSION, runner.file_checksum(str(failed_acl)))))
    monkeypatch.delenv('PGOPTIONS')
    with pytest.raises(psycopg.errors.DivisionByZero):
        prepare_database(empty_schema.schema, empty_schema.password)
    assert not is_ready(empty_schema)
    with psycopg.connect() as conn:
        assert runner.database_state(conn, empty_schema.schema) == 'schema_only'
        assert not conn.execute('SELECT has_column_privilege(%s,%s,%s,%s)',
            ('carsharing_api', empty_schema.schema + '.schema_migrations', 'version', 'SELECT')).fetchone()[0]
    monkeypatch.setattr(runner, 'ACL_FILE', original_acl)
    monkeypatch.setattr(runner, 'ACL_RELEASES', original_releases)
    prepare_database(empty_schema.schema, empty_schema.password)
    assert is_ready(empty_schema)


@pytest.mark.parametrize('damage', [
    "DELETE FROM schema_migrations WHERE version='baseline_v1'",
    "DELETE FROM schema_migrations WHERE version='backend_acl_v2'",
    'TRUNCATE schema_migrations', 'DROP TABLE schema_migrations',
    'ALTER TABLE users DROP CONSTRAINT baseline_v1_installed',
    'ALTER TABLE users DROP CONSTRAINT backend_acl_v1_installed',
    "INSERT INTO schema_migrations(version) VALUES ('unknown_future')",
    "CREATE FUNCTION register_client() RETURNS integer LANGUAGE sql AS 'SELECT 1'",
])
def test_damaged_completed_installation_is_never_repaired(runtime, monkeypatch, damage):
    monkeypatch.setenv('PGOPTIONS', owner_environment(runtime.schema)['PGOPTIONS'])
    with psycopg.connect() as conn:
        # A local transaction tests both checks without committing damage.
        conn.execute(damage)
        with pytest.raises(runner.MigrationStateError):
            runner.database_state(conn, runtime.schema)
        conn.rollback()
    # Exercise the actual installer and HTTP against committed damage too.
    with psycopg.connect(autocommit=True) as conn:
        backup = conn.execute('SELECT version,applied_at FROM schema_migrations').fetchall()
        if damage == 'DROP TABLE schema_migrations':
            conn.execute('ALTER TABLE schema_migrations RENAME TO saved_ledger')
        else:
            conn.execute(damage)
        try:
            assert not is_ready(runtime)
            with pytest.raises(runner.MigrationStateError):
                runner.migrate()
        finally:
            if damage == 'DROP TABLE schema_migrations':
                conn.execute('ALTER TABLE saved_ledger RENAME TO schema_migrations')
            elif damage.startswith('ALTER TABLE'):
                marker = damage.rsplit(' ', 1)[1]
                conn.execute(sql.SQL('ALTER TABLE users ADD CONSTRAINT {} CHECK (id IS NOT NULL)')
                             .format(sql.Identifier(marker)))
            elif damage.startswith('CREATE FUNCTION'):
                conn.execute('DROP FUNCTION register_client()')
            else:
                conn.execute('DELETE FROM schema_migrations')
                with conn.cursor() as cursor:
                    cursor.executemany('INSERT INTO schema_migrations(version,applied_at) VALUES (%s,%s)', backup)
    assert is_ready(runtime)


@pytest.mark.parametrize('body', [
    'CREATE TABLE unexpected(id integer)',
    'CREATE DOMAIN unexpected AS integer',
    'CREATE COLLATION unexpected FROM "C"',
    "CREATE FUNCTION unexpected() RETURNS integer LANGUAGE sql AS 'SELECT 1'",
    'CREATE TABLE schema_migrations(version text PRIMARY KEY, applied_at timestamptz DEFAULT now())',
])
def test_nonempty_unknown_schema_is_rejected(empty_schema, body):
    with psycopg.connect() as conn:
        conn.execute(body)
    with pytest.raises(runner.MigrationStateError):
        runner.migrate()


def test_setup_explains_unsupported_state_without_server_details(empty_schema, runtime, monkeypatch):
    with psycopg.connect() as conn:
        conn.execute('CREATE TABLE unexpected(id integer)')
    monkeypatch.delenv('PGOPTIONS')
    result = subprocess.run([sys.executable, '-m', 'scripts.manage_db', 'migrate'],
        env=dict(os.environ, DB_SCHEMA=empty_schema.schema, API_DB_PASSWORD=empty_schema.password + '-rejected'),
        capture_output=True, text=True)
    assert result.returncode == 1
    assert 'Missing migration history' in result.stderr
    assert empty_schema.password not in result.stderr + result.stdout
    assert 'Traceback' not in result.stderr
    assert is_ready(runtime)  # Rejection must not rotate the shared LOGIN password.


def test_portable_reference_matches_independent_catalog(runtime):
    name = 'reference_test_' + uuid4().hex
    snapshot = (REFERENCE / 'populated.sql').read_text().replace('sql_reference_55', name)
    with psycopg.connect(autocommit=True) as conn:
        try:
            conn.execute(snapshot)
            actual = catalog(conn, name)
            expected = json.loads((REFERENCE / 'catalog.json').read_text())
            # The populated snapshot intentionally enabled payment declines.
            actual['settings'] = expected['settings']
            # pg_dump omits explicit owner-only ACL when it equals the default.
            for fingerprint in (actual, expected):
                relations = {r[0]: r[1:3] for r in fingerprint['relations']}
                for entry in fingerprint['table_acl']:
                    if entry[1] is None and entry[0] in relations:
                        kind, owner = relations[entry[0]]
                        entry[1] = conn.execute('SELECT acldefault(%s::"char",%s::regrole)::text',
                            ('s' if kind == 'S' else 'r', owner)).fetchone()[0]
            assert actual == expected
            assert conn.execute(sql.SQL('SELECT decline FROM {}.payment_simulator_config')
                                .format(sql.Identifier(name))).fetchone() == (True,)
        finally:
            conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(name)))
