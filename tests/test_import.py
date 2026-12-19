import os
import uuid
import csv
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import psycopg
from psycopg import sql
import pytest
from sqlalchemy import event, select, func
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from db import run
from import_vehicles import import_csv, checked_batch, CSVImportError, HEADER
from migrate import migrate
from migrate import BASELINE_VERSION, MIGRATIONS
from app.orm import Vehicle, Maintenance
from scripts.orm_db import operator_session
from test_administration import deployment as deployment, workspace as workspace
from test_rentals_api import db
from test_vehicles_api import garage as garage, create_vehicle


def test_import_commit_rollback_and_repeat_migration(tmp_path, monkeypatch):
    schema = "import_test_" + uuid.uuid4().hex
    run(f"CREATE SCHEMA {schema};")
    try:
        monkeypatch.setenv("PGOPTIONS", os.environ.get("PGOPTIONS","") + " -c search_path="+schema)
        migrate()
        run("INSERT INTO brands(name) VALUES ('Brand'); INSERT INTO models(brand_id,name,category) VALUES(1,'Model','B');")
        path = tmp_path / "cars.csv"
        header = ",".join(HEADER)+"\n"
        rows = ("1,CAR1,TEST0000000000001,2020,petrol,14,100,2025-01-01T10:00:00+03:00\n"
                "1,CAR2,TEST0000000000002,2020,petrol,15,100,2025-01-01T10:00:00+03:00\n")
        path.write_text(header+rows.replace("petrol,15","petrol,101"),encoding="utf-8")
        with pytest.raises(RuntimeError,match="CSV record 3"):
            import_csv(path)
        assert run("SELECT (SELECT count(*) FROM vehicles),(SELECT count(*) FROM maintenance);",tuples=True).strip()=="0|0"
        path.write_text(header+rows,encoding="utf-8")
        import_csv(path)
        migrate()
        assert run("SELECT status FROM vehicles ORDER BY fuel_level;",tuples=True).splitlines()==["maintenance","available"]
        assert run("SELECT reason FROM maintenance;",tuples=True).strip()=="low_fuel"
        assert set(run("SELECT version FROM schema_migrations;", tuples=True).splitlines()) == {
            BASELINE_VERSION, *(version for version, _ in MIGRATIONS)}
    finally:
        run(f"DROP SCHEMA {schema} CASCADE;")


@pytest.fixture
def imported(orm_database, monkeypatch):
    factory, settings = orm_database
    monkeypatch.setenv('PGOPTIONS', f'-c search_path=pg_catalog,{settings.schema},pg_temp -c datestyle=ISO,DMY')
    return SimpleNamespace(factory=factory, settings=settings)


def row(index, **changes):
    result = dict(model_id='1', plate=f'CSV-{index}', vin=f'TEST{index:013d}',
        manufacture_year='2020', fuel_type='petrol', fuel_level='14', kilometrage='100',
        commissioned_at='2025-01-01T10:00:00+03:00')
    result.update(changes)
    return [result[name] for name in HEADER]


def csv_file(tmp_path, rows, *, header=HEADER, encoding='utf-8'):
    path = tmp_path / 'vehicles.csv'
    with path.open('w', encoding=encoding, newline='') as target:
        writer = csv.writer(target)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def snapshot(ws):
    return {table: db(ws, sql.SQL('SELECT to_jsonb(t) FROM {} t ORDER BY to_jsonb(t)').format(sql.Identifier(table)))
            for table in ('vehicles', 'maintenance', 'audit_log')}


def test_bom_boundaries_normalization_and_unordered_returning(imported, tmp_path, monkeypatch):
    ws = imported
    rows = [row(i, fuel_level=str(fuel), plate=f'  csv-{i}ß  ', vin=f' test{i:013d} ',
        fuel_type=' petrol ', commissioned_at=f'2025-01-0{i+1}T00:00:00Z')
        for i, fuel in enumerate((0, 14, 15, 100))]
    execute = Session.execute

    def reverse_returning(session, statement, *args, **kwargs):
        result = execute(session, statement, *args, **kwargs)
        if getattr(statement, 'is_insert', False) and statement.table.name == 'vehicles':
            return SimpleNamespace(all=lambda: result.all()[::-1])
        return result

    monkeypatch.setattr(Session, 'execute', reverse_returning)
    import_csv(csv_file(tmp_path, rows, encoding='utf-8-sig'), batch_size=4)
    cars = db(ws, "SELECT license_plate_number,vin,fuel_level,status FROM vehicles WHERE license_plate_number LIKE 'CSV-%%' ORDER BY fuel_level")
    expected = db(ws, 'SELECT upper(btrim(%s))', (rows[0][1],))[0][0]
    assert cars[0][0] == expected
    assert [(r[2], r[3]) for r in cars] == [(0, 'maintenance'), (14, 'maintenance'), (15, 'available'), (100, 'available')]
    jobs = db(ws, "SELECT v.fuel_level,m.opened_at=v.commissioned_at,m.reason,m.origin FROM maintenance m JOIN vehicles v ON v.id=m.vehicle_id ORDER BY v.fuel_level")
    assert jobs == [(0, True, 'low_fuel', 'auto_low_fuel'), (14, True, 'low_fuel', 'auto_low_fuel')]
    assert db(ws, "SELECT count(*),bool_and(actor_id IS NULL) FROM audit_log WHERE entity='vehicles' AND new_row->>'license_plate_number' LIKE 'CSV-%%'") == [(4, True)]


@pytest.mark.parametrize('field,value', [
    ('model_id', 'not-an-id'), ('model_id', '9223372036854775808'), ('model_id', '9999'),
    ('manufacture_year', '2020.0'), ('manufacture_year', '1885'), ('manufacture_year', '2026'),
    ('manufacture_year', '32768'), ('fuel_level', '-1'),
    pytest.param('fuel_level', '101', marks=pytest.mark.demo),
    ('fuel_level', '32768'), ('fuel_level', 'bad'), ('kilometrage', '-1'),
    ('kilometrage', '2147483648'), ('vin', 'invalid'), ('plate', '  '), ('fuel_type', '  '),
    ('commissioned_at', 'invalid+00:00'),
])
def test_late_data_error_names_source_record_and_rolls_back_every_batch(imported, tmp_path, field, value):
    ws = imported
    before = snapshot(ws)
    rows = [row(i) for i in range(5)]
    rows[-1][HEADER.index(field)] = value
    with pytest.raises(CSVImportError, match='CSV record 6') as error:
        import_csv(csv_file(tmp_path, rows), batch_size=2)
    assert error.value.record == 6 and snapshot(ws) == before


@pytest.mark.parametrize('field', ['vin', 'plate'])
@pytest.mark.parametrize('batch_size', [2, 4])
def test_normalized_duplicates_within_and_between_batches(imported, tmp_path, field, batch_size):
    ws = imported
    rows = [row(i) for i in range(3)]
    rows[2][HEADER.index(field)] = ' ' + rows[0][HEADER.index(field)].lower() + ' '
    before = snapshot(ws)
    with pytest.raises(CSVImportError, match=f'CSV record 4.*duplicate {field}'):
        import_csv(csv_file(tmp_path, rows), batch_size=batch_size)
    assert snapshot(ws) == before


@pytest.mark.parametrize('field,column', [('vin', 'vin'), ('plate', 'license_plate_number')])
def test_existing_conflict_precedes_later_conversion_error(imported, tmp_path, field, column):
    ws = imported
    rows = [row(0), row(1, model_id='bad')]
    rows[0][HEADER.index(field)] = db(ws, sql.SQL('SELECT {} FROM vehicles LIMIT 1').format(sql.Identifier(column)))[0][0]
    before = snapshot(ws)
    with pytest.raises(CSVImportError, match='CSV record 2'):
        import_csv(csv_file(tmp_path, rows), batch_size=2)
    assert snapshot(ws) == before


def test_diagnostic_probe_does_not_leave_prefix_vehicles_jobs_or_audit(imported):
    with operator_session(lock_key=7812510601) as session:
        checked_batch(session, [(2, *row(0)), (3, *row(1))])
        counts = lambda: (session.scalar(select(func.count()).select_from(Vehicle)),
                          session.scalar(select(func.count()).select_from(Maintenance)),
                          session.connection().exec_driver_sql('SELECT count(*) FROM audit_log').scalar())
        before = counts()
        with pytest.raises(CSVImportError, match='CSV record 5'):
            checked_batch(session, [(4, *row(2)), (5, *row(2))])
        assert counts() == before


@pytest.mark.demo
def test_success_uses_grouped_writes_and_one_commit(imported, tmp_path):
    ws = imported
    statements, commits, visible = [], [], []
    before = db(ws, 'SELECT count(*) FROM vehicles')[0][0]

    def statement(conn, cursor, text, parameters, context, many):
        statements.append((text, many))

    def observe(conn, cursor, text, parameters, context, many):
        if text.startswith('INSERT INTO') and '.vehicles ' in text:
            visible.append(db(ws, 'SELECT count(*) FROM vehicles')[0][0])

    def commit(conn):
        commits.append(True)

    event.listen(Engine, 'before_cursor_execute', statement)
    event.listen(Engine, 'after_cursor_execute', observe)
    event.listen(Engine, 'commit', commit)
    try:
        import_csv(csv_file(tmp_path, [row(i) for i in range(7)]), batch_size=3)
    finally:
        event.remove(Engine, 'before_cursor_execute', statement)
        event.remove(Engine, 'after_cursor_execute', observe)
        event.remove(Engine, 'commit', commit)
    vehicles = [(s, many) for s, many in statements if s.startswith('INSERT INTO') and '.vehicles ' in s]
    jobs = [(s, many) for s, many in statements if s.startswith('INSERT INTO') and '.maintenance ' in s]
    normalizations = [s for s, _ in statements if s.startswith('SELECT ') and 'csv_input' in s]
    assert len(vehicles) == len(jobs) == len(normalizations) == ceil(7 / 3)
    assert all(many for _, many in vehicles[:2]) and all(many for _, many in jobs[:2])
    assert all('), (' in statement.split(' VALUES ', 1)[1]
               for statement, _ in vehicles[:2] + jobs[:2])
    assert len(commits) == 1 and visible == [before] * 3
    assert db(ws, 'SELECT count(*) FROM vehicles') == [(before + 7,)]


@pytest.mark.parametrize('point', ['vehicles', 'maintenance', 'audit_log'])
def test_late_sql_failure_rolls_back_jobs_and_sql_audit(imported, tmp_path, point):
    ws = imported
    condition = {'vehicles': "NEW.license_plate_number='CSV-4'",
        'maintenance': "EXISTS(SELECT FROM vehicles WHERE id=NEW.vehicle_id AND license_plate_number='CSV-4')",
        'audit_log': "NEW.new_row->>'license_plate_number'='CSV-4'"}[point]
    db(ws, sql.SQL("""CREATE FUNCTION fail_import() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
        IF {condition} THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='private import failure'; END IF;
        RETURN NEW; END $$;
        CREATE TRIGGER zz_fail_import AFTER INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION fail_import();""").format(
        condition=sql.SQL(condition), table=sql.Identifier(point)))
    before = snapshot(ws)
    with pytest.raises(CSVImportError, match='CSV record 6') as error:
        import_csv(csv_file(tmp_path, [row(i) for i in range(5)]), batch_size=2)
    assert 'private import failure' not in str(error.value)
    assert snapshot(ws) == before


@pytest.mark.demo
def test_commit_failure_rolls_back_entire_file_and_retry_has_no_extra_audit(imported, tmp_path):
    ws = imported
    db(ws, """CREATE FUNCTION fail_import_commit() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='private deferred failure'; END $$;
        CREATE CONSTRAINT TRIGGER fail_import_commit AFTER INSERT ON audit_log
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_import_commit();""")
    before = snapshot(ws)
    path = csv_file(tmp_path, [row(i) for i in range(3)])
    with pytest.raises(RuntimeError, match='Import transaction failed; no records committed'):
        import_csv(path, batch_size=2)
    assert snapshot(ws) == before
    db(ws, 'DROP TRIGGER fail_import_commit ON audit_log')
    import_csv(path, batch_size=2)
    assert len(snapshot(ws)['audit_log']) == len(before['audit_log']) + 3
    after = snapshot(ws)
    with pytest.raises(CSVImportError, match='CSV record 2'):
        import_csv(path, batch_size=2)
    assert snapshot(ws) == after


def test_nonrepeatable_statement_failure_aborts_without_guessing_a_source_row(imported, tmp_path):
    ws = imported
    db(ws, """CREATE SEQUENCE import_attempt;
        CREATE FUNCTION fail_first_batch() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
        IF nextval('import_attempt')=1 THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='private failure'; END IF;
        RETURN NULL; END $$;
        CREATE TRIGGER fail_first_batch AFTER INSERT ON vehicles FOR EACH STATEMENT EXECUTE FUNCTION fail_first_batch();""")
    before = snapshot(ws)
    with pytest.raises(RuntimeError, match='CSV records 2-3: batch failed; could not isolate a record'):
        import_csv(csv_file(tmp_path, [row(0), row(1)]), batch_size=2)
    assert snapshot(ws) == before


@pytest.mark.parametrize('tail', [
    '1,bad\n',
    '1,A,TEST0000000000999,2020,petrol,14,100,2025-01-01T00:00:00\n',
    '1,"multi\nline",TEST0000000000999,2020,petrol,14,100,2025-01-01T00:00:00Z\n',
    '1,"unclosed\n',
])
def test_late_csv_format_error_rolls_back_previous_batches(imported, tmp_path, tail):
    ws = imported
    path = csv_file(tmp_path, [row(0), row(1)])
    with path.open('a', encoding='utf-8', newline='') as target:
        target.write(tail)
    before = snapshot(ws)
    with pytest.raises(ValueError, match='CSV record 4'):
        import_csv(path, batch_size=2)
    assert snapshot(ws) == before


@pytest.mark.parametrize('header', [[], HEADER[::-1], HEADER + ['extra']])
def test_header_must_match_exactly(tmp_path, header):
    with pytest.raises(ValueError, match='header'):
        import_csv(csv_file(tmp_path, [], header=header))


@pytest.mark.parametrize('size', [0, -1, True, 5001, 1.5])
def test_batch_size_is_bounded_before_connecting(tmp_path, size):
    with pytest.raises(ValueError, match='batch_size'):
        import_csv(tmp_path / 'missing.csv', batch_size=size)


def test_pgoptions_datestyle_and_moscow_year_boundary(imported, tmp_path):
    ws = imported
    rows = [row(0, manufacture_year='2026', commissioned_at='2025-12-31T21:00:00Z'),
            row(1, commissioned_at='02/01/2025 00:00:00+00:00'),
            row(2, commissioned_at='12000-01-01T00:00:00+00:00')]
    import_csv(csv_file(tmp_path, rows), batch_size=2)
    assert db(ws, "SELECT license_plate_number,to_char(commissioned_at AT TIME ZONE 'Europe/Moscow','YYYY-MM-DD HH24:MI'),manufacture_year FROM vehicles WHERE license_plate_number LIKE 'CSV-%%' ORDER BY license_plate_number") == [
        ('CSV-0', '2026-01-01 00:00', 2026), ('CSV-1', '2025-01-02 03:00', 2020),
        ('CSV-2', '12000-01-01 03:00', 2020)]


def test_import_waits_for_shared_migration_generator_advisory_lock(imported, tmp_path, monkeypatch):
    ws = imported
    marker = 'csv_lock_' + uuid.uuid4().hex
    monkeypatch.setenv('PGAPPNAME', marker)
    path = csv_file(tmp_path, [row(0)])
    before = snapshot(ws)
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        blocker.execute('SELECT pg_advisory_xact_lock(7812510601)')
        pending = pool.submit(import_csv, path)
        try:
            deadline = time.monotonic() + 5
            while not db(ws, "SELECT count(*) FROM pg_stat_activity WHERE application_name=%s AND wait_event_type='Lock' AND wait_event='advisory'", (marker,))[0][0]:
                assert time.monotonic() < deadline, 'import did not wait for the shared lock'
                time.sleep(0.01)
            assert not pending.done() and snapshot(ws) == before
        finally:
            blocker.commit()
        pending.result(timeout=10)
    assert db(ws, "SELECT count(*) FROM vehicles WHERE license_plate_number='CSV-0'") == [(1,)]


@pytest.mark.parametrize('entrypoint', ['file', 'module'])
def test_real_cli_operator_options_without_api_settings_matches_http(garage, tmp_path, entrypoint):
    ws = garage
    root = Path(__file__).resolve().parents[1]
    rows = [row(i, model_id=str(ws.model), fuel_level=str(fuel)) for i, fuel in enumerate((14, 15))]
    path = csv_file(tmp_path, rows)
    env = {key: value for key, value in os.environ.items() if not key.startswith('DB_') and key != 'JWT_SECRET'}
    env['PGOPTIONS'] = f'-c role=carsharing_owner -c search_path=pg_catalog,{ws.settings.schema},pg_temp -c statement_timeout=5000'
    command = [sys.executable] + ([str(root / 'scripts/import_vehicles.py')] if entrypoint == 'file'
                                else ['-m', 'scripts.import_vehicles']) + [str(path), '--batch-size', '2']
    result = subprocess.run(command, cwd=tmp_path if entrypoint == 'file' else root, env=env, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout == 'Import committed.\n', result.stderr
    cards = ws.client.get('/admin/vehicles', headers=ws.headers).json()['items']
    assert [(car['fuel_level'], car['status']) for car in cards] == [(14, 'maintenance'), (15, 'available')]
    jobs = ws.client.get('/maintenance', headers=ws.headers).json()['items']
    assert len(jobs) == 1 and jobs[0]['vehicle_id'] == cards[0]['id']
    assert [car['id'] for car in ws.client.get('/vehicles/available', headers=ws.client_headers).json()['items']] == [cards[1]['id']]
    live = create_vehicle(ws, model_id=ws.model, fuel_level=14)
    assert live['status'] == cards[0]['status'] and live['fuel_level'] == cards[0]['fuel_level']
    before = snapshot(ws)
    repeated = subprocess.run(command, cwd=tmp_path if entrypoint == 'file' else root, env=env, capture_output=True, text=True)
    assert repeated.returncode == 1 and 'CSV record 2' in repeated.stderr and 'Traceback' not in repeated.stderr
    assert snapshot(ws) == before
