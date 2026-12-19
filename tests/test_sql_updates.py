"""Phase 3: released baselines, subsequent schema/ACL releases and damaged history."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.database import is_ready
from app.main import create_app
from scripts.manage_db import prepare_database, owner_environment
import scripts.migrate as runner
from test_runtime import runtime
from test_sql_baseline import empty_schema
from test_sql_rejection import snapshot
from test_administration import deployment, workspace
from test_rentals_api import fleet, start, db
from test_finish_api import finish
from test_payments_api import pay, debts
from test_maintenance_api import open_job, close_job

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def installed(empty_schema, monkeypatch):
    monkeypatch.delenv('PGOPTIONS')
    prepare_database(empty_schema.schema, empty_schema.password)
    return empty_schema


@pytest.fixture
def release(tmp_path, monkeypatch):
    """Publish a real CLI application copy; all fictitious releases stay in tmp_path."""
    for directory in ('scripts', 'app', 'sql'):
        shutil.copytree(ROOT / directory, tmp_path / directory)
    original = (tmp_path / 'scripts/migrate.py').read_text()
    migrations = runner.MIGRATIONS
    acls = runner.ACL_RELEASES
    acl_sql = (tmp_path / 'sql' / runner.ACL_FILE).read_text(encoding='utf-8-sig')

    def publish(*, files=(), acl=None):
        versions = (*migrations, *(v for v, _ in files))
        for (_, filename), body in files:
            (tmp_path / 'sql' / filename).write_text(body, encoding='utf-8')
        monkeypatch.setattr(runner, 'SQL', tmp_path / 'sql')
        monkeypatch.setattr(runner, 'MIGRATIONS', versions)
        releases = acls
        current_acl = acls[-1][0]
        if acl is not None:
            current_acl = 'backend_acl_v2'
            (tmp_path / 'sql' / runner.ACL_FILE).write_text(acl_sql + '\n' + acl, encoding='utf-8')
            releases = (*acls, (current_acl, runner.file_checksum(runner.ACL_FILE)))
        else:
            (tmp_path / 'sql' / runner.ACL_FILE).write_text(acl_sql, encoding='utf-8')
        monkeypatch.setattr(runner, 'ACL_RELEASES', releases)
        monkeypatch.setattr(runner, 'ACL_VERSION', current_acl)
        declarations = f'MIGRATIONS = {versions!r}\nACL_RELEASES = {releases!r}\nACL_VERSION = {current_acl!r}\n\n'
        (tmp_path / 'scripts/migrate.py').write_text(
            original.replace('class MigrationStateError', declarations + 'class MigrationStateError'), encoding='utf-8')

    def cli(settings, *, success=True, root=tmp_path):
        env = dict(os.environ, DB_SCHEMA=settings.schema, API_DB_PASSWORD=settings.password, PYTHONPATH=str(root))
        env.pop('PGOPTIONS', None)
        result = subprocess.run([sys.executable, '-m', 'scripts.manage_db', 'migrate'],
                                cwd=root, env=env, capture_output=True, text=True)
        assert result.returncode == (0 if success else 1), result.stderr
        assert settings.password not in result.stderr + result.stdout
        assert 'Traceback' not in result.stderr
        return result

    return SimpleNamespace(publish=publish, cli=cli, root=tmp_path)


INDEX = (('0004_test_index', 'migrations/0004_test_index.sql'),
         'CREATE INDEX test_update_index ON rentals(start_time);')
NEXT_INDEX = (('0005_test_index', 'migrations/0005_test_index.sql'),
              'CREATE INDEX test_update_next_index ON payments(attempted_at);')
ACL = 'GRANT SELECT(applied_at) ON schema_migrations TO carsharing_api;'


def saved(settings, *, deployment=False):
    with psycopg.connect(options='', autocommit=True) as conn:
        result = snapshot(conn, settings.schema, deployment=deployment)
        result['completion'] = conn.execute("""SELECT obj_description(oid,'pg_constraint')
            FROM pg_constraint WHERE conrelid=%s::regclass AND conname=%s""",
            (settings.schema + '.users', runner.HISTORY_MARKER)).fetchall()
        return result


def values(state):
    return {k: v for k, v in state.items() if k not in {'catalog', 'completion', 'schema_migrations'}}


@pytest.mark.demo
def test_populated_upgrade_replays_all_receipts_and_preserves_every_value(fleet, release):
    ws = fleet
    db(ws, """WITH promo AS (INSERT INTO promocodes(code,percent,valid_from,valid_until)
        VALUES ('PRESERVED',10,clock_timestamp()-interval '1 day',clock_timestamp()+interval '1 day') RETURNING id)
        INSERT INTO user_promocodes(user_id,promocode_id,assigned_at) SELECT %s,id,clock_timestamp() FROM promo""",
        (ws.regular_id,))
    keys = [uuid4() for _ in range(5)]
    trip = start(ws, key=keys[0], tariff_id=ws.tariffs[1]).json()
    db(ws, 'UPDATE payment_simulator_config SET decline=true')
    returned = finish(ws, trip['rental_id'], key=keys[1], end_fuel=14).json()
    paid = pay(ws, trip['rental_id'], key=keys[2]).json()
    assert paid['status'] == 'failed' and returned['payment_status'] == 'failed'
    opened = open_job(ws, key=keys[3], vehicle_id=ws.vehicles[1]).json()
    closed = close_job(ws, opened['maintenance_id'], key=keys[4]).json()
    report = debts(ws).json()
    before = saved(ws.settings)
    # Чистая установка применяет только текущую версию прав.
    initial_acl = runner.ACL_VERSION
    release.publish(files=(INDEX,), acl=ACL)
    assert not is_ready(ws.settings)
    for attempt in range(3):
        release.cli(ws.settings)
        with TestClient(create_app(ws.settings)) as client:
            assert client.get('/health').status_code == 200
        current = saved(ws.settings)
        assert values(current) == values(before)
        assert all(row in current['schema_migrations'] for row in before['schema_migrations'])
        objects = deepcopy(current['catalog'])
        for section in ('indexes', 'table_acl'):
            objects[section] = [row for row in objects[section] if row[0] != 'test_update_index']
        objects['column_acl'] = [row for row in objects['column_acl']
                                 if row[:2] != ['schema_migrations', 'applied_at']]
        assert objects == before['catalog']
        assert debts(ws).json() == report
        assert start(ws, key=keys[0], tariff_id=ws.tariffs[1]).json() == trip
        assert finish(ws, trip['rental_id'], key=keys[1], end_fuel=14).json() == returned
        assert pay(ws, trip['rental_id'], key=keys[2]).json() == paid
        assert open_job(ws, key=keys[3], vehicle_id=ws.vehicles[1]).json() == opened
        assert close_job(ws, opened['maintenance_id'], key=keys[4]).json() == closed
        assert saved(ws.settings) == current
        if attempt == 0:
            upgraded = current
        else:
            assert current == upgraded
    assert {r[0]['version'] for r in upgraded['schema_migrations']} == {
        runner.BASELINE_VERSION, *(v for v, _ in runner.MIGRATIONS), initial_acl, runner.ACL_VERSION}
    with psycopg.connect(**ws.settings.connection_kwargs(), autocommit=True) as conn:
        assert conn.execute("SELECT has_column_privilege(current_user,%s,'applied_at','SELECT')",
                            (ws.settings.schema + '.schema_migrations',)).fetchone() == (True,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql.SQL("INSERT INTO {}.audit_log(entity,entity_id,action,new_row) VALUES ('users',1,'INSERT','{{}}')")
                         .format(sql.Identifier(ws.settings.schema)))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql.SQL("COMMENT ON CONSTRAINT {} ON {}.users IS 'tampered'").format(
                sql.Identifier(runner.HISTORY_MARKER), sql.Identifier(ws.settings.schema)))
    # An older application must refuse this known newer database without any writes.
    before_old = saved(ws.settings, deployment=True)
    release.cli(ws.settings, success=False, root=ROOT)
    assert saved(ws.settings, deployment=True) == before_old
    # ACL replay restores a lost grant, retaining both schema and ACL applied_at.
    db(ws, 'REVOKE SELECT(applied_at) ON schema_migrations FROM carsharing_api')
    release.cli(ws.settings)
    assert saved(ws.settings) == upgraded
    # New operations retain SQL audit context after the upgrade, too.
    opened_after = open_job(ws, vehicle_id=ws.vehicles[2])
    assert opened_after.status_code == 201, opened_after.text
    assert db(ws, 'SELECT actor_id FROM audit_log ORDER BY id DESC LIMIT 1') == [(ws.admin_id,)]
    assert db(ws, "SELECT nullif(current_setting('app.actor_id',true),'')") == [(None,)]


@pytest.mark.parametrize('failure', ['migration', 'acl', 'acl_only'])
def test_failed_release_rolls_back_stage_and_can_resume(installed, release, monkeypatch, failure):
    before = saved(installed)
    if failure == 'migration':
        bad = (INDEX[0], INDEX[1] + ' SELECT 1/0;')
        release.publish(files=(bad, NEXT_INDEX))
    elif failure == 'acl':
        release.publish(files=(INDEX,), acl=ACL + ' SELECT 1/0;')
    else:
        release.publish(acl=ACL + ' SELECT 1/0;')
    release.cli(installed, success=False)
    assert not is_ready(installed)
    failed = saved(installed)
    assert values(failed) == values(before)
    assert all(row in failed['schema_migrations'] for row in before['schema_migrations'])
    with psycopg.connect(options='', autocommit=True) as conn:
        exists = conn.execute('SELECT to_regclass(%s)', (installed.schema + '.test_update_index',)).fetchone()[0]
        assert (exists is None) == (failure != 'acl')
        assert not conn.execute("SELECT has_column_privilege('carsharing_api',%s,'applied_at','SELECT')",
                                (installed.schema + '.schema_migrations',)).fetchone()[0]
    if failure == 'migration':
        assert failed == before
        release.publish(files=(INDEX, NEXT_INDEX))
    elif failure == 'acl':
        assert runner.ACL_VERSION not in {r[0]['version'] for r in failed['schema_migrations']}
        release.publish(files=(INDEX,), acl=ACL)
    else:
        assert failed == before
        release.publish(acl=ACL)
    release.cli(installed)
    assert is_ready(installed)
    finished = saved(installed)
    for _ in range(2):
        release.cli(installed)
        assert saved(installed) == finished


@pytest.mark.parametrize('damage', [
    "DELETE FROM schema_migrations WHERE version='0004_test_index'",
    "DELETE FROM schema_migrations WHERE version='0005_test_index'",
    "DELETE FROM schema_migrations WHERE version='baseline_v1'",
    "DELETE FROM schema_migrations WHERE version='backend_acl_v1'",
    "DELETE FROM schema_migrations WHERE version='backend_acl_v2'",
    'TRUNCATE schema_migrations', 'DROP TABLE schema_migrations',
    'ALTER TABLE users DROP CONSTRAINT baseline_v1_installed',
    'ALTER TABLE users DROP CONSTRAINT backend_acl_v1_installed',
    'ALTER TABLE users DROP CONSTRAINT migration_history_v1_installed',
    "COMMENT ON CONSTRAINT migration_history_v1_installed ON users IS NULL",
    "COMMENT ON CONSTRAINT migration_history_v1_installed ON users IS '[]'",
    "INSERT INTO schema_migrations(version) VALUES ('unknown_newer')",
    "CREATE FUNCTION start_rental(integer) RETURNS integer LANGUAGE sql AS 'SELECT 1'",
])
def test_damage_never_repairs_completed_history(installed, release, monkeypatch, damage):
    release.publish(files=(INDEX, NEXT_INDEX), acl=ACL)
    release.cli(installed)
    with psycopg.connect(options='', autocommit=True) as conn:
        conn.execute(sql.SQL('SET search_path={}').format(sql.Identifier(installed.schema)))
        conn.execute(damage)
    before = saved(installed, deployment=True)
    for _ in range(2):
        release.cli(installed, success=False)
        monkeypatch.setenv('PGOPTIONS', owner_environment(installed.schema)['PGOPTIONS'])
        with pytest.raises(runner.MigrationStateError):
            runner.migrate()
        monkeypatch.delenv('PGOPTIONS')
        with TestClient(create_app(installed)) as client:
            assert client.get('/health').status_code == 503
        assert saved(installed, deployment=True) == before


@pytest.mark.parametrize('source', ['baseline', 'applied_migration', 'applied_acl', 'missing_migration', 'invalid_utf8'])
def test_changed_applied_sources_are_rejected_before_credentials(installed, release, source):
    release.publish(files=(INDEX,), acl=ACL)
    release.cli(installed)
    if source == 'baseline':
        (release.root / 'sql' / runner.BASELINE_FILES[0]).write_text('SELECT 1;')
    elif source == 'applied_migration':
        (release.root / 'sql' / INDEX[0][1]).write_text(INDEX[1] + '\n-- changed after release')
    elif source == 'applied_acl':
        (release.root / 'sql' / runner.ACL_FILE).write_text('SELECT 1;')
    elif source == 'missing_migration':
        (release.root / 'sql' / INDEX[0][1]).unlink()
    else:
        (release.root / 'sql' / INDEX[0][1]).write_bytes(b'\xff')
    before = saved(installed, deployment=True)
    release.cli(installed, success=False)
    assert not is_ready(installed)
    assert saved(installed, deployment=True) == before


def test_fresh_install_records_only_the_acl_snapshot_actually_applied(empty_schema, release):
    release.publish(files=(INDEX,), acl=ACL)
    release.cli(empty_schema)
    current = saved(empty_schema)
    assert 'backend_acl_v1' not in {r[0]['version'] for r in current['schema_migrations']}
    assert 'backend_acl_v2' in {r[0]['version'] for r in current['schema_migrations']}
    assert is_ready(empty_schema)
    for _ in range(2):
        release.cli(empty_schema)
        assert saved(empty_schema) == current


def test_concurrent_setup_serializes_future_schema_and_acl(installed, release):
    release.publish(files=(INDEX,), acl=ACL)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: release.cli(installed), range(2)))
    assert all(result.returncode == 0 for result in results)
    assert is_ready(installed)
    current = saved(installed)
    release.cli(installed)
    assert saved(installed) == current


@pytest.mark.parametrize('previous_acl', [False, True])
def test_genuine_previous_baseline_upgrades_without_changing_original_times(empty_schema, release, previous_acl):
    # Reproduce a baseline without the history migration, optionally with ACL.
    with psycopg.connect() as conn:
        for filename in runner.BASELINE_FILES:
            conn.execute(runner.read_sql(filename))
        conn.execute("INSERT INTO schema_migrations(version) VALUES ('baseline_v1')")
        if previous_acl:
            # Only grant access to objects available before 0002_services_enabled.
            acl = runner.read_sql(runner.ACL_FILE).replace('lock_services, ', '')
            acl = acl.replace('(name,price,enabled)', '(name,price)')
            conn.execute(acl)
            conn.execute(sql.SQL('ALTER TABLE users ADD CONSTRAINT {} CHECK(id IS NOT NULL)')
                         .format(sql.Identifier(runner.ACL_MARKER)))
            conn.execute("INSERT INTO schema_migrations(version) VALUES ('backend_acl_v1')")
        conn.execute('UPDATE payment_simulator_config SET decline=true')
    before = saved(empty_schema)
    assert not is_ready(empty_schema)
    release.publish(files=(INDEX,), acl=ACL)
    release.cli(empty_schema)
    after = saved(empty_schema)
    assert values(after) == values(before)
    assert all(row in after['schema_migrations'] for row in before['schema_migrations'])
    assert is_ready(empty_schema)


def test_schema_update_waits_for_acl_even_when_snapshot_version_is_unchanged(installed, release, monkeypatch):
    before = saved(installed)
    release.publish(files=(INDEX,))
    monkeypatch.setenv('PGOPTIONS', owner_environment(installed.schema)['PGOPTIONS'])
    runner.migrate()
    assert not is_ready(installed)
    with psycopg.connect() as conn:
        assert runner.database_state(conn, installed.schema) == 'acl_pending'
    pending = saved(installed)
    assert values(pending) == values(before)
    monkeypatch.delenv('PGOPTIONS')
    release.cli(installed)
    assert is_ready(installed)
    assert saved(installed)['schema_migrations'] == pending['schema_migrations']


def test_initial_history_migration_failure_leaves_no_partial_baseline(empty_schema, release):
    release.publish()
    filename = release.root / 'sql' / runner.MIGRATIONS[0][1]
    filename.write_text(filename.read_text() + '\nSELECT 1/0;')
    release.cli(empty_schema, success=False)
    with psycopg.connect(options='', autocommit=True) as conn:
        assert runner.database_state(conn, empty_schema.schema) == 'empty'
    assert not is_ready(empty_schema)


@pytest.mark.parametrize('manifest', ['duplicate', 'reordered', 'gap', 'unknown_acl'])
def test_incompatible_manifest_refuses_existing_installation(installed, release, monkeypatch, manifest):
    release.publish(files=(INDEX, NEXT_INDEX), acl=ACL)
    release.cli(installed)
    before = saved(installed, deployment=True)
    versions = runner.MIGRATIONS
    if manifest == 'duplicate':
        monkeypatch.setattr(runner, 'MIGRATIONS', (*versions, versions[-1]))
    elif manifest == 'reordered':
        monkeypatch.setattr(runner, 'MIGRATIONS', (versions[0], versions[2], versions[1]))
    elif manifest == 'gap':
        monkeypatch.setattr(runner, 'MIGRATIONS', (versions[0], versions[2]))
    else:
        monkeypatch.setattr(runner, 'ACL_RELEASES', runner.ACL_RELEASES[:1])
        monkeypatch.setattr(runner, 'ACL_VERSION', 'backend_acl_v1')
    monkeypatch.setenv('PGOPTIONS', owner_environment(installed.schema)['PGOPTIONS'])
    with pytest.raises(runner.MigrationStateError):
        runner.migrate()
    assert not is_ready(installed)
    assert saved(installed, deployment=True) == before
