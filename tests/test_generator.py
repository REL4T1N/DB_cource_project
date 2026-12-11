"""Generator acceptance on installations created by the current baseline setup."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from time import monotonic, perf_counter, sleep
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient

from app.main import create_app
from app.database import is_ready
from app.security import Tokens
import scripts.benchmark as timing
from scripts.migrate import database_state, MigrationStateError
from scripts.benchmark import benchmark
from scripts.db import run
from scripts.fixture_simulation import GENERATOR_VERSION, key
from scripts.generate_data import EMPTY_MODELS, generate
from scripts.manage_db import prepare_database
from test_runtime import runtime
from reports import report_sql
from test_sql_rejection import snapshot


@pytest.fixture
def seed_space(monkeypatch, runtime):
    schemas = []
    def create():
        name = 'seed_test_' + uuid4().hex
        schemas.append(name)
        with monkeypatch.context() as setup:
            setup.delenv('PGOPTIONS', raising=False)
            prepare_database(name, runtime.password)
        monkeypatch.setenv('PGOPTIONS', f'-c search_path=pg_catalog,{name},pg_temp -c timezone=UTC')
        return SimpleNamespace(schema=name, settings=replace(runtime, schema=name))
    try:
        yield create
    finally:
        with psycopg.connect(autocommit=True) as conn:
            for name in schemas:
                conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(name)))


def db(ws, statement, params=()):
    with psycopg.connect() as conn:
        conn.execute(sql.SQL('SET LOCAL search_path={}').format(sql.Identifier(ws.schema)))
        conn.execute("SET LOCAL TIME ZONE 'Europe/Moscow'")
        cursor = conn.execute(statement, params)
        return cursor.fetchall() if cursor.description else None


def fingerprints(ws):
    return {model.__tablename__: db(ws, sql.SQL("SELECT md5(coalesce(string_agg(md5(to_jsonb(t)::text),',' "
        "ORDER BY to_jsonb(t)),'')) FROM {} t").format(sql.Identifier(model.__tablename__)))[0][0]
        for model in EMPTY_MODELS}


def assert_empty(ws):
    assert all(db(ws, sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(m.__tablename__))) == [(0,)]
               for m in EMPTY_MODELS)
    assert db(ws, 'SELECT count(*) FROM audit_log') == [(0,)]
    assert db(ws, 'SELECT count(*) FROM mv_monthly_revenue') == [(0,)]


def invariants(ws, count):
    assert db(ws, "SELECT count(*) FILTER(WHERE status='completed'),count(*) FILTER(WHERE status='active') FROM rentals")[0][0] == count
    active = db(ws, "SELECT count(*) FROM rentals WHERE status='active'")[0][0]
    assert 0 < active <= 32
    assert db(ws, """WITH h AS (
        SELECT *,lead(start_time) OVER w AS next_start,lead(start_km) OVER w AS next_km,
            lead(start_fuel) OVER w AS next_fuel FROM rentals WINDOW w AS(PARTITION BY vehicle_id ORDER BY start_time))
        SELECT count(*) FROM h LEFT JOIN maintenance m ON m.source_rental_id=h.id WHERE
        (h.status='completed' AND ((h.end_fuel<15)<>(m.id IS NOT NULL)
            OR h.end_fuel<>h.start_fuel-CASE WHEN h.distance_km=0 THEN 0 ELSE greatest(1,round(h.distance_km*0.16)) END
            OR m.opened_at<>h.end_time OR m.vehicle_id<>h.vehicle_id))
        OR (next_start IS NOT NULL AND (end_time IS NULL OR next_start<end_time OR next_km<>end_km
            OR next_fuel<>coalesce(m.close_fuel,end_fuel) OR (m.id IS NOT NULL AND
                (m.closed_at IS NULL OR next_start<m.closed_at))))
        OR (m.closed_at IS NOT NULL AND (m.close_km<>h.end_km OR m.close_fuel NOT BETWEEN 90 AND 100))""") == [(0,)]
    assert db(ws, """WITH h AS(SELECT *,lag(end_time) OVER(PARTITION BY user_id ORDER BY start_time) AS previous_end
        FROM rentals) SELECT count(*) FROM h WHERE previous_end>start_time""") == [(0,)]
    assert db(ws, """SELECT count(*) FROM vehicles v WHERE
        (status='rented')<>EXISTS(SELECT FROM rentals r WHERE r.vehicle_id=v.id AND r.status='active')
        OR (status='maintenance')<>EXISTS(SELECT FROM maintenance m WHERE m.vehicle_id=v.id AND m.closed_at IS NULL)""") == [(0,)]
    assert db(ws, """SELECT count(*) FROM rentals r WHERE status='completed' AND price<>round(
        unit_rate*(CASE WHEN billing_mode='km' THEN distance_km ELSE greatest(1,ceil(extract(epoch FROM end_time-start_time)/60)) END)
        *(1-discount_pct/100)+(SELECT coalesce(sum(unit_price),0) FROM rental_services WHERE rental_id=r.id),2)""") == [(0,)]
    assert db(ws, """SELECT count(*) FILTER(WHERE p.status='failed'),count(DISTINCT r.id) FILTER(WHERE p.status='failed'
        AND EXISTS(SELECT FROM payments ok WHERE ok.rental_id=r.id AND ok.status='succeeded'))
        FROM payments p JOIN rentals r ON r.id=p.rental_id""") == [(2, 1)]
    assert db(ws, """SELECT count(*) FROM rentals r WHERE status='completed' AND price>0 AND NOT EXISTS
        (SELECT FROM payments p WHERE p.rental_id=r.id AND p.status='succeeded')""") == [(1,)]
    assert db(ws, """SELECT EXISTS(SELECT FROM rentals WHERE distance_km=0 AND billing_mode='km' AND price=0),
        EXISTS(SELECT FROM rentals WHERE end_fuel=15),EXISTS(SELECT FROM rentals WHERE discount_pct=100),
        EXISTS(SELECT FROM services s WHERE NOT EXISTS(SELECT FROM rental_services WHERE service_id=s.id)),
        EXISTS(SELECT FROM users u WHERE verification_status='verified' AND NOT EXISTS(SELECT FROM rentals WHERE user_id=u.id)),
        (SELECT count(*) FROM user_promocodes WHERE used_at IS NOT NULL)""") == [(True, True, True, True, True, 2)]
    assert db(ws, "SELECT entity,action,count(*) FROM audit_log GROUP BY entity,action ORDER BY entity,action") == [
        ('rentals', 'INSERT', count + active), ('rentals', 'UPDATE', count),
        ('vehicles', 'INSERT', 33), ('vehicles', 'UPDATE', 32)]
    assert db(ws, """SELECT count(*) FROM audit_log WHERE actor_id IS NOT NULL OR (entity='rentals' AND action='UPDATE'
        AND (old_row->>'status'<>'active' OR new_row->>'status'<>'completed'))""") == [(0,)]
    assert db(ws, """SELECT (SELECT coalesce(sum(revenue),0) FROM mv_monthly_revenue)=
        (SELECT sum(amount) FROM payments WHERE status='succeeded')""") == [(True,)]
    assert db(ws, 'SELECT count(*) FROM users') == [(102,)]
    assert db(ws, 'SELECT count(*) FROM vehicles') == [(33,)]
    return active


def measured_generate(count, profile):
    statements, commits = [], []
    def record(conn, cursor, statement, params, context, many):
        statements.append(statement)
    def committed(conn):
        commits.append(True)
    event.listen(Engine, 'before_cursor_execute', record)
    event.listen(Engine, 'commit', committed)
    started = perf_counter()
    try:
        stats = generate(count, 42, profile)
    finally:
        event.remove(Engine, 'before_cursor_execute', record)
        event.remove(Engine, 'commit', committed)
    stats.update(seconds=round(perf_counter()-started, 3), sql_statements=len(statements))
    assert len(commits) == 1 and sum('REFRESH MATERIALIZED VIEW' in s for s in statements) == 1
    assert len(statements) < count // 2
    assert any(s.startswith('INSERT INTO') and '.rentals ' in s and '), (' in s for s in statements)
    assert any(s.startswith('UPDATE ') and 'fixture_updates' in s for s in statements)
    assert not any('setseed' in s or 'calculate_price(' in s or 'start_rental(' in s for s in statements)
    return stats


@pytest.mark.parametrize('count,profile', [(1000, 'demo'), (100000, 'load')])
def test_two_fresh_runs_are_reproducible_atomic_and_consistent(seed_space, count, profile):
    measurements, hashes = [], []
    for _ in range(2):
        ws = seed_space()
        stats = measured_generate(count, profile)
        assert invariants(ws, count) == stats['active']
        assert stats['rentals'] == count + stats['active'] and stats['payments'] == count + 1
        assert stats['version'] == GENERATOR_VERSION
        hashes.append(fingerprints(ws))
        measurements.append(stats)
        for number in range(1, 10):
            # Run the retained SQL analytics, including their joins and calendar windows.
            run(report_sql(number) + ';', tuples=True, variables=dict(
                from_ts='2025-01-01T00:00:00+03:00', to_ts='2026-01-01T00:00:00+03:00', min_rentals=1))
    assert hashes[0] == hashes[1]
    destination = os.environ.get('GENERATOR_METRICS_FILE')
    if destination:
        path = Path(destination)
        document = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        document.update(generator=GENERATOR_VERSION, python=platform.python_version(),
            postgres=db(ws, 'SELECT version()')[0][0], timezone='Europe/Moscow',
            comparison='All 14 business tables. SQL audit coverage and snapshots are checked separately; clock timestamps are not compared.')
        document[profile] = dict(runs=measurements, fingerprints=hashes[0])
        path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(json.dumps(dict(profile=profile, runs=measurements)))


def test_returning_order_and_batch_limit_do_not_break_references(seed_space, monkeypatch):
    ws = seed_space()
    execute = Session.execute
    def reversed_results(session, statement, *args, **kwargs):
        result = execute(session, statement, *args, **kwargs)
        if getattr(statement, 'is_insert', False):
            return SimpleNamespace(all=lambda: result.all()[::-1])
        return result
    monkeypatch.setattr(Session, 'execute', reversed_results)
    stats = generate(1000, 7, batch_size=37)
    assert invariants(ws, 1000) == stats['active']
    assert stats['batches'] == 28


@pytest.mark.parametrize('model', ['brands', 'services'])
def test_nonempty_database_is_rejected_without_any_change(seed_space, model):
    ws = seed_space()
    statement = "INSERT INTO brands(name) VALUES ('Keep')" if model == 'brands' else "INSERT INTO services(name,price) VALUES ('Keep',0)"
    db(ws, statement)
    before = fingerprints(ws)
    with pytest.raises(RuntimeError, match='Fixture requires an empty database'):
        generate(1000, 42)
    assert fingerprints(ws) == before
    assert db(ws, 'SELECT count(*) FROM audit_log') == [(0,)]


@pytest.mark.parametrize('point', ['rentals', 'payments', 'maintenance', 'audit_log', 'vehicles', 'refresh', 'commit'])
def test_late_failure_rolls_back_every_batch_audit_and_refresh(seed_space, point):
    ws = seed_space()
    if point not in {'refresh', 'commit'}:
        condition = {
            'rentals': f"NEW.start_key='{key('real-start-600')}'::uuid",
            'payments': f"EXISTS(SELECT FROM rentals WHERE id=NEW.rental_id AND start_key='{key('real-start-600')}'::uuid)",
            'maintenance': '(SELECT count(*) FROM rentals)>900',
            'audit_log': f"NEW.new_row->>'start_key'='{key('real-start-600')}'",
            'vehicles': "TG_OP='UPDATE'",
        }[point]
        db(ws, sql.SQL("""CREATE FUNCTION fail_generation() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
            IF {condition} THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='injected late failure'; END IF;
            RETURN NEW; END $$; CREATE TRIGGER fail_generation AFTER INSERT OR UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION fail_generation();""").format(condition=sql.SQL(condition), table=sql.Identifier(point)))
    elif point == 'commit':
        db(ws, """CREATE FUNCTION fail_generation() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='injected commit failure'; END $$;
            CREATE CONSTRAINT TRIGGER fail_generation AFTER INSERT ON audit_log
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_generation();""")
    def fail_refresh(conn, cursor, statement, params, context, many):
        if statement.startswith('REFRESH MATERIALIZED VIEW'):
            raise RuntimeError('injected refresh failure')
    if point == 'refresh':
        event.listen(Engine, 'before_cursor_execute', fail_refresh)
    try:
        with pytest.raises((DBAPIError, RuntimeError), match='injected'):
            generate(1000, 42)
    finally:
        if point == 'refresh':
            event.remove(Engine, 'before_cursor_execute', fail_refresh)
    assert_empty(ws)
    if point != 'refresh':
        table = 'audit_log' if point == 'commit' else point
        db(ws, sql.SQL('DROP TRIGGER fail_generation ON {}').format(sql.Identifier(table)))
    # Identity sequences may have advanced on rollback. References must still work.
    generate(1000, 42)
    invariants(ws, 1000)


def test_generator_waits_for_shared_import_migration_lock(seed_space, monkeypatch):
    ws = seed_space()
    marker = 'generator_lock_' + uuid4().hex
    monkeypatch.setenv('PGAPPNAME', marker)
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        blocker.execute('SELECT pg_advisory_xact_lock(7812510601)')
        future = pool.submit(generate, 1000, 42)
        try:
            deadline = monotonic() + 5
            while not db(ws, "SELECT count(*) FROM pg_stat_activity WHERE application_name=%s AND wait_event_type='Lock' AND wait_event='advisory'", (marker,))[0][0]:
                assert monotonic() < deadline
                sleep(.01)
            assert not future.done()
            assert_empty(ws)
        finally:
            blocker.commit()
        future.result(timeout=30)
    invariants(ws, 1000)


@pytest.mark.parametrize('arguments', [(999,42,'demo'),(1000,-1,'demo'),(1000,2**31,'demo'),
    (1000,42,'unknown'),(1000,42,'load'),(True,42,'demo'),(1000,True,'demo')])
def test_invalid_options_are_rejected_before_connection(arguments):
    with pytest.raises(ValueError):
        generate(*arguments)


@pytest.mark.parametrize('entrypoint', ['file', 'module'])
def test_real_cli_preserves_pgoptions_and_needs_no_api_settings(seed_space, entrypoint):
    ws = seed_space()
    root = Path(__file__).resolve().parents[1]
    env = {k:v for k,v in os.environ.items() if not k.startswith('DB_') and k != 'JWT_SECRET'}
    command = [sys.executable] + ([str(root / 'scripts/generate_data.py')] if entrypoint == 'file'
        else ['-m', 'scripts.generate_data']) + ['--seed','42','--batch-size','200']
    result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout == 'Generated 1000 completed trips and their payments.\n', result.stderr
    invariants(ws, 1000)
    before = fingerprints(ws)
    result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and 'empty database' in result.stderr and 'Traceback' not in result.stderr
    assert fingerprints(ws) == before


def test_benchmark_uses_python_load_generator_and_records_version(tmp_path, seed_space, monkeypatch):
    ws = seed_space()
    db(ws, "INSERT INTO brands(name) VALUES ('Preserved outside benchmark')")
    options = os.environ['PGOPTIONS'] + ' -c role=postgres -c datestyle=ISO,DMY -c statement_timeout=20000'
    monkeypatch.setenv('PGOPTIONS', options)
    with psycopg.connect(autocommit=True) as conn:
        original = snapshot(conn, ws.schema, deployment=False)
    original_run = timing.run
    stages = []

    def observe(statement, **kwargs):
        if 'FROM pg_stat_user_indexes' in statement:
            with psycopg.connect(autocommit=True) as conn:
                schema, role, timeout, dates = conn.execute("SELECT current_schema(),current_user,"
                    "current_setting('statement_timeout'),current_setting('datestyle')").fetchone()
                assert schema.startswith('benchmark_') and schema != ws.schema
                assert (role, timeout, dates) == ('postgres', '20s', 'ISO, DMY')
                assert conn.execute('SELECT version FROM schema_migrations').fetchall() == []
                with pytest.raises(MigrationStateError):
                    database_state(conn, schema)
                settings = replace(ws.settings, schema=schema, user=conn.info.user, password=conn.info.password)
                with TestClient(create_app(settings)) as client:
                    assert client.get('/health').status_code == 503
                stages.append(schema)
        return original_run(statement, **kwargs)

    monkeypatch.setattr(timing, 'run', observe)
    benchmark(tmp_path)
    assert os.environ['PGOPTIONS'] == options
    with psycopg.connect(autocommit=True) as conn:
        assert snapshot(conn, ws.schema, deployment=False) == original
        assert conn.execute('SELECT to_regnamespace(%s)', (stages[0],)).fetchone() == (None,)
    metadata = json.loads((tmp_path / 'metadata.json').read_text())
    assert metadata['generation']['version'] == GENERATOR_VERSION
    assert metadata['generation']['completed'] == 100000
    assert metadata['generation']['sql_statements'] < 50000
    assert metadata['generation']['seconds'] > 0
    assert len(list(tmp_path.glob('before_*.json'))) == len(list(tmp_path.glob('after_*.json'))) == 9
    assert stages == [metadata['schema']] * 2
    assert metadata['schema_source']['ready_installation'] is False
    assert metadata['schema_source']['omitted_indexes'] == 'baseline/03_indexes.sql'
    reading = {'available_vehicles_id', 'successful_payments_time', 'client_rentals_time'}
    expected = {row[0] for row in original['catalog']['indexes']}
    before = {row['name'] for row in metadata['before_indexes']}
    after = {row['name'] for row in metadata['after_indexes']}
    assert before == expected - reading
    assert after == expected and after - before == reading
    assert {'one_active_vehicle', 'one_active_client', 'one_successful_payment', 'one_open_maintenance'} <= before
    for path in (*tmp_path.glob('before_*.json'), *tmp_path.glob('after_*.json')):
        assert json.loads(path.read_text())[0]['Plan']
    print(json.dumps({'benchmark_generation': metadata['generation'], 'artifacts': str(tmp_path)}))


@pytest.mark.parametrize('cleanup_fails', [False, True])
def test_benchmark_failure_restores_pgoptions_and_preserves_caller(tmp_path, seed_space, monkeypatch, cleanup_fails):
    ws = seed_space()
    options = os.environ['PGOPTIONS']
    db(ws, "INSERT INTO brands(name) VALUES ('Untouched by failure')")
    before = fingerprints(ws)
    original_run = timing.run
    created = []

    def observe(statement, **kwargs):
        if statement.startswith('CREATE SCHEMA '):
            created.append(statement.split()[2].rstrip(';'))
        if cleanup_fails and statement.startswith('DROP SCHEMA '):
            raise RuntimeError('injected cleanup failure')
        return original_run(statement, **kwargs)

    def fail_generation(*args):
        raise RuntimeError('injected generation failure')

    monkeypatch.setattr(timing, 'run', observe)
    monkeypatch.setattr(timing, 'generate', fail_generation)
    try:
        with pytest.raises(RuntimeError, match='injected'):
            benchmark(tmp_path)
        assert os.environ['PGOPTIONS'] == options
        assert fingerprints(ws) == before
        with psycopg.connect(autocommit=True) as conn:
            remaining = conn.execute('SELECT to_regnamespace(%s)', (created[0],)).fetchone()[0]
            assert (remaining is not None) == cleanup_fails
    finally:
        if cleanup_fails and created:
            with psycopg.connect(autocommit=True) as conn:
                conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(created[0])))


def test_demo_reports_and_materialized_totals_are_available_through_api(seed_space):
    ws = seed_space()
    generate(1000, 42)
    assert is_ready(ws.settings)
    with TestClient(create_app(ws.settings)) as client:
        headers = {'Authorization': 'Bearer ' + Tokens(ws.settings).issue(1)}
        for number in range(1, 10):
            params = {} if number in (1, 3, 9) else {
                'from': '2025-01-01T00:00:00+03:00', 'to': '2026-01-01T00:00:00+03:00'}
            response = client.get(f'/reports/{number}', params=params, headers=headers)
            assert response.status_code == 200, response.text
            assert response.json()['report_id'] == number
        result = client.get('/reports/4', headers=headers, params={
            'from': '2025-01-01T00:00:00+03:00', 'to': '2026-01-01T00:00:00+03:00'})
        assert sum(Decimal(row['revenue']) for row in result.json()['items']) == (
            db(ws, 'SELECT sum(revenue) FROM mv_monthly_revenue')[0][0])
