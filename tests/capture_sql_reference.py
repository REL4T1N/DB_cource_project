"""One-off capture: run against the frozen pre-baseline image, never at runtime."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import os

import psycopg
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.security import Tokens

from scripts.manage_db import prepare_database
import scripts.migrate as source_runner

assert not hasattr(source_runner, 'BASELINE_VERSION'), 'Capture requires the pre-baseline image'
MIGRATIONS = source_runner.MIGRATIONS
FUNCTION_UPDATES = source_runner.FUNCTION_UPDATES

sys.path.insert(0, '/work/tests')
from schema_catalog import catalog

target = Path('/work/tests/reference_55_56')
target.mkdir(exist_ok=True)
schema = 'sql_reference_55'
with psycopg.connect(autocommit=True) as conn:
    assert conn.info.dbname == 'carsharing_test' and conn.info.host == 'db'
    # This capture-only schema lives in the isolated test Compose cluster.
    conn.execute('DROP SCHEMA IF EXISTS sql_reference_55 CASCADE')
prepare_database(schema, 'ephemeral-capture-password')
with psycopg.connect(autocommit=True) as conn:
    conn.execute(f'SET search_path={schema}')
    (target / 'catalog.json').write_text(json.dumps(catalog(conn, schema), ensure_ascii=False, indent=2) + '\n')
    functions = conn.execute('SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace=%s::regnamespace ORDER BY proname', (schema,)).fetchall()
    (target / 'final_functions.sql').write_text('\n'.join(r[0].rstrip() + ';' for r in functions) + '\n')
    conn.execute(Path('/app/tests/control.sql').read_text())
    conn.execute("""
        UPDATE users SET verification_status='verified' WHERE id=2;
        INSERT INTO users(full_name,phone,email,birth_date,password_hash,role,verification_status)
        VALUES ('Reference administrator','+73333333333','admin@example.test','1980-01-01','disabled','admin',NULL);
        INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,fuel_level,kilometrage,status,commissioned_at)
        VALUES (1,'ACTIVE','ABCDEFGH123456780',2020,'petrol',50,100,'rented','2025-01-01'),
               (1,'MAINT','ABCDEFGH123456781',2020,'petrol',14,100,'maintenance','2025-01-01');
        INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,status,start_km,start_fuel,billing_mode,unit_rate,start_key,start_payload)
        VALUES (2,2,1,'2025-03-01','active',100,50,'minute',10,'10000000-0000-0000-0000-000000000001','{"vehicle_id":2,"tariff_id":1,"service_ids":[],"promo_code":null}');
        INSERT INTO maintenance(vehicle_id,opened_by,origin,reason,opened_at,open_key)
        VALUES (3,3,'manual','Reference maintenance','2025-03-01','10000000-0000-0000-0000-000000000002');
        INSERT INTO promocodes(code,percent,valid_from,valid_until) VALUES ('REFERENCE',10,'2025-01-01','2030-01-01');
        INSERT INTO user_promocodes(user_id,promocode_id,assigned_at) VALUES (2,1,'2025-02-01');
        DELETE FROM payments WHERE rental_id=3;
        INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
        SELECT id,price,'failed',end_time,finish_key FROM rentals WHERE id=3;
        UPDATE payment_simulator_config SET decline=true;
        REFRESH MATERIALIZED VIEW mv_monthly_revenue;
    """)
    ledger = conn.execute('SELECT version FROM schema_migrations ORDER BY version').fetchall()
    conn.execute("""
        INSERT INTO users(full_name,phone,email,birth_date,password_hash,verification_status)
        VALUES ('Receipt client','+74444444444','receipts@example.test','1990-01-01','disabled','verified');
        INSERT INTO driving_licenses(user_id,driving_license_id,issue_date,expiration_date)
        VALUES (4,'REFERENCE-LICENSE','2020-01-01','2099-01-01');
        INSERT INTO license_categories(license_id,category) VALUES (1,'B');
    """)
settings = Settings(host='db', port=5432, database='carsharing_test', user='carsharing_backend',
                    password='ephemeral-capture-password', schema=schema, jwt_secret=os.urandom(32).hex())
commands = []
with TestClient(create_app(settings)) as client:
    def command(actor, path, key, payload=None):
        headers = {'Authorization': 'Bearer ' + Tokens(settings).issue(actor), 'Idempotency-Key': key}
        result = client.post(path, headers=headers, json=payload) if payload is not None else client.post(path, headers=headers)
        assert result.status_code in {200, 201}, result.text
        commands.append(dict(actor_id=actor, path=path, key=key, payload=payload,
                             status=result.status_code, result=result.json()))
        return result.json()

    trip = command(4, '/rentals', '20000000-0000-0000-0000-000000000001', {'vehicle_id': 1, 'tariff_id': 1})
    command(4, f'/rentals/{trip["rental_id"]}/finish', '20000000-0000-0000-0000-000000000002',
            {'end_km': 70, 'end_fuel': 14})
    command(4, f'/rentals/{trip["rental_id"]}/payments', '20000000-0000-0000-0000-000000000003')
    command(3, '/maintenance/1/close', '20000000-0000-0000-0000-000000000004', {'end_km': 100, 'end_fuel': 50})
    command(3, '/maintenance', '20000000-0000-0000-0000-000000000005', {'vehicle_id': 3, 'reason': 'Reference next inspection'})
(target / 'commands.json').write_text(json.dumps(commands, ensure_ascii=False, indent=2) + '\n')
versions = list(MIGRATIONS) + [v for v, _ in FUNCTION_UPDATES] + ['56_backend_roles.sql']
source = Path('/app/sql')
(target / 'manifest.json').write_text(json.dumps({
    'source_commit': '0ae0be8fd739d9ef8f54da4a7f7cafb87676cc32',
    'required_versions': versions,
    'sha256': {f: hashlib.sha256((source / f).read_bytes()).hexdigest() for f in (*MIGRATIONS, '56_backend_roles.sql')},
}, indent=2) + '\n')
dump = subprocess.check_output(['pg_dump', '-U', 'postgres', '-n', schema, '--inserts', '--no-comments']).decode()
dump = '\n'.join(line for line in dump.splitlines() if not line.startswith('\\') and line != 'SET transaction_timeout = 0;') + '\n'
(target / 'populated.sql').write_text(dump)
print('Captured independent 55/56 catalog and populated snapshot:', len(ledger), 'versions')
