"""Phase 2: reject historical installations without changing any deployment state."""
from dataclasses import replace
from hashlib import sha256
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

from app.main import create_app
import scripts.migrate as runner
from schema_catalog import catalog
from test_runtime import runtime
from test_sql_baseline import empty_schema

ROOT = Path(__file__).resolve().parents[1]
HISTORICAL_VERSIONS = json.loads((ROOT / 'tests/reference_55_56/manifest.json').read_text())['required_versions']


def snapshot(conn, schema, *, deployment=True):
    """Full values, sequence state, objects, ACL and cluster deployment configuration."""
    result = {'catalog': catalog(conn, schema)}
    for name, kind in conn.execute("""SELECT relname,relkind FROM pg_class
            WHERE relnamespace=%s::regnamespace AND relkind IN ('r','m','S') ORDER BY 1""", (schema,)):
        relation = sql.Identifier(schema, name)
        if kind == 'S':
            result[name] = conn.execute(sql.SQL('SELECT last_value,is_called FROM {}').format(relation)).fetchall()
        else:
            result[name] = conn.execute(sql.SQL('SELECT to_jsonb(t) FROM {} t ORDER BY to_jsonb(t)::text')
                                        .format(relation)).fetchall()
    if not deployment:
        return result
    # Hash secret-bearing role state so failures cannot print even password hashes.
    roles = conn.execute("""SELECT to_jsonb(r)::text FROM pg_authid r WHERE rolname IN
        ('carsharing_owner','carsharing_api','carsharing_backend') ORDER BY rolname""").fetchall()
    result['credentials'] = sha256(repr(roles).encode()).hexdigest()
    result['role_settings'] = conn.execute('SELECT * FROM pg_db_role_setting ORDER BY setdatabase,setrole').fetchall()
    result['database_acl'] = conn.execute('SELECT datacl::text FROM pg_database WHERE datname=current_database()').fetchall()
    return result


@pytest.fixture
def historical(empty_schema):
    """Minimal test-owned history; never load the equivalence snapshot to install an old DB."""
    with psycopg.connect() as conn:
        conn.execute('''CREATE TABLE users(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            email text, CONSTRAINT orm_cutover_55 CHECK (id IS NOT NULL));
            CREATE TABLE vehicles(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, payload jsonb);
            CREATE TABLE audit_log(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, payload jsonb);
            CREATE TABLE payment_simulator_config(singleton boolean PRIMARY KEY, decline boolean);
            INSERT INTO payment_simulator_config VALUES (true,true);
            CREATE TABLE schema_migrations(version text PRIMARY KEY, applied_at timestamptz DEFAULT now());
            CREATE MATERIALIZED VIEW mv_monthly_revenue AS SELECT * FROM vehicles;
            GRANT USAGE ON SCHEMA ''' + empty_schema.schema + ''' TO carsharing_api;
            GRANT SELECT(version) ON schema_migrations TO carsharing_api;''')
        with conn.cursor() as cursor:
            cursor.executemany('INSERT INTO schema_migrations(version) VALUES (%s)',
                [(v,) for v in HISTORICAL_VERSIONS])
    return empty_schema


@pytest.mark.parametrize('state', [
    'populated', 'unpopulated', 'earlier', 'mixed', 'adopted', 'no_ledger',
    'lost_baseline', 'lost_acl',
    'acl44', 'acl46', 'acl48', 'acl50', 'acl52', 'acl54',
])
def test_setup_and_migrate_reject_history_without_writes(historical, runtime, monkeypatch, tmp_path, state):
    with psycopg.connect(options='', autocommit=True) as conn:
        conn.execute(sql.SQL('SET search_path={}').format(sql.Identifier(historical.schema)))
        if state != 'unpopulated':
            conn.execute('''INSERT INTO users(email) VALUES ('preserved@example.test');
                INSERT INTO vehicles(payload) VALUES ('{"odometer":345,"fuel":14}');
                INSERT INTO audit_log(payload) VALUES ('{"event":"preserve","actor":1}');
                SELECT nextval(pg_get_serial_sequence('vehicles','id'))''')
        if state == 'earlier':
            conn.execute("DELETE FROM schema_migrations WHERE version IN ('55_retire_legacy_functions.sql','56_backend_roles.sql')")
            conn.execute('ALTER TABLE users DROP CONSTRAINT orm_cutover_55')
        if state.startswith('acl'):
            boundary = int(state[3:])
            retained = [v for v in HISTORICAL_VERSIONS if int(v[:2]) < boundary]
            retained.append(f'{boundary}_backend_roles.sql')
            conn.execute('DELETE FROM schema_migrations')
            with conn.cursor() as cursor:
                cursor.executemany('INSERT INTO schema_migrations(version) VALUES (%s)', [(v,) for v in retained])
            conn.execute('ALTER TABLE users DROP CONSTRAINT orm_cutover_55')
        if state in {'mixed', 'adopted', 'lost_baseline', 'lost_acl'}:
            conn.execute('''ALTER TABLE users ADD CONSTRAINT baseline_v1_installed CHECK (id IS NOT NULL);
                ALTER TABLE users ADD CONSTRAINT backend_acl_v1_installed CHECK (id IS NOT NULL);
                INSERT INTO schema_migrations(version) VALUES ('baseline_v1'),('backend_acl_v1')''')
        if state == 'adopted':
            conn.execute('ALTER TABLE users ADD CONSTRAINT baseline_v1_adopted CHECK (id IS NOT NULL)')
        if state == 'lost_baseline':
            conn.execute("DELETE FROM schema_migrations WHERE version='baseline_v1'")
        if state == 'lost_acl':
            conn.execute("DELETE FROM schema_migrations WHERE version='backend_acl_v1'")
        if state == 'no_ledger':
            conn.execute('DROP TABLE schema_migrations')
        before = snapshot(conn, historical.schema)
        # A refusal must happen before opening baseline, seed, or any other SQL file.
        original_sql = runner.SQL
        monkeypatch.setattr(runner, 'SQL', tmp_path / 'absent-sql')
        for _ in range(2):
            with pytest.raises(runner.MigrationStateError):
                runner.migrate()
            assert snapshot(conn, historical.schema) == before
        monkeypatch.setattr(runner, 'SQL', original_sql)
        monkeypatch.delenv('PGOPTIONS')
        result = subprocess.run([sys.executable, '-m', 'scripts.manage_db', 'migrate'],
            env=dict(os.environ, DB_SCHEMA=historical.schema, API_DB_PASSWORD=runtime.password + '-rejected'),
            capture_output=True, text=True)
        assert result.returncode == 1
        assert any(message in result.stderr for message in
                   ('migration history', 'Missing migration history'))
        assert 'Traceback' not in result.stderr
        assert runtime.password not in result.stdout + result.stderr
        assert snapshot(conn, historical.schema) == before
        with TestClient(create_app(historical)) as client:
            assert client.get('/health').status_code == 503
        with TestClient(create_app(runtime)) as client:
            assert client.get('/health').status_code == 200


def test_separate_clean_install_login_and_repeats_leave_old_schema_untouched(historical, monkeypatch, tmp_path):
    """Ship/install with no legacy module, historical SQL or reference artifacts available."""
    for directory in ('scripts', 'app'):
        shutil.copytree(ROOT / directory, tmp_path / directory,
                        ignore=shutil.ignore_patterns('__pycache__'))
    for directory in ('baseline', 'permissions', 'migrations'):
        shutil.copytree(ROOT / 'sql' / directory, tmp_path / 'sql' / directory)
    name = 'phase2_clean_' + uuid4().hex
    clean = replace(historical, schema=name)
    monkeypatch.delenv('PGOPTIONS')
    env = dict(os.environ, DB_SCHEMA=name, API_DB_PASSWORD=clean.password, PYTHONPATH=str(tmp_path))
    with psycopg.connect(autocommit=True) as conn:
        before = snapshot(conn, historical.schema, deployment=False)
        try:
            for attempt in range(3):
                result = subprocess.run([sys.executable, '-m', 'scripts.manage_db', 'migrate'],
                                        cwd=tmp_path, env=env, capture_output=True, text=True)
                assert result.returncode == 0, result.stderr
                assert snapshot(conn, historical.schema, deployment=False) == before
                rows = conn.execute(sql.SQL('SELECT version,applied_at FROM {}.schema_migrations ORDER BY version')
                                    .format(sql.Identifier(name))).fetchall()
                if attempt == 0:
                    original = rows
                    with TestClient(create_app(clean)) as client:
                        assert client.get('/health').status_code == 200
                        data = {'full_name': 'Phase Two Client', 'birth_date': '2000-04-12',
                                'phone': '+79995550202', 'email': 'phase2@example.test',
                                'password': 'Phase two password 123!'}
                        response = client.post('/auth/register', json=data)
                        assert response.status_code == 201, response.text
                        response = client.post('/auth/login', json={k: data[k] for k in ('email', 'password')})
                        assert response.status_code == 200, response.text
                        token = response.json()['access_token']
                else:
                    assert rows == original
                with TestClient(create_app(clean)) as client:
                    response = client.get('/me', headers={'Authorization': 'Bearer ' + token})
                    assert response.status_code == 200, response.text
                    assert response.json()['next_action'] == 'submit_license'
                with TestClient(create_app(historical)) as client:
                    assert client.get('/health').status_code == 503
        finally:
            conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(name)))
