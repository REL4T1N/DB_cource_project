"""Fleet ORM preserves deferred rollback, no-op auditing and numeric precision."""
import psycopg
from psycopg import sql
import pytest
from sqlalchemy.exc import IntegrityError

from app.catalog import Catalog
from app.catalog_schemas import BrandRequest, ModelRequest
from app.orm import Vehicle
from app.transactions import operation
from app.vehicle_schemas import VehicleRequest
from app.vehicles import Vehicles
from test_administration import deployment, workspace
from test_vehicles_api import garage, create_vehicle, patch, vehicle_data
from test_rentals_api import db
from test_finish_api import state
from scripts.manage_db import prepare_database
from baseline_setup import populated_baseline


@pytest.mark.parametrize('command', ['create', 'patch', 'delete'])
def test_fleet_commit_failure_rolls_back_vehicle_job_and_audit(garage, command):
    ws = garage
    car = create_vehicle(ws)
    before = state(ws)
    schema = sql.Identifier(ws.settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("""CREATE FUNCTION {}.fail_fleet_commit() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION USING ERRCODE='XX000',
            MESSAGE='private deferred fleet failure'; END $$;
            CREATE CONSTRAINT TRIGGER fail_fleet_commit AFTER INSERT ON {}.audit_log
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {}.fail_fleet_commit();
            """).format(schema, schema, schema))
        calls = {
            'create': lambda: ws.client.post('/admin/vehicles', headers=ws.headers,
                                            json=vehicle_data(ws.model, fuel_level=14)),
            'patch': lambda: patch(ws, car['id'], fuel_type='diesel'),
            'delete': lambda: ws.client.delete(f'/admin/vehicles/{car["id"]}', headers=ws.headers),
        }
        try:
            response = calls[command]()
            assert response.status_code == 500 and response.json() == {'code': 'INTERNAL_ERROR'}
            assert state(ws) == before
        finally:
            conn.execute(sql.SQL('DROP TRIGGER fail_fleet_commit ON {}.audit_log; '
                                 'DROP FUNCTION {}.fail_fleet_commit()').format(schema, schema))


def test_unchanged_patch_still_creates_one_sql_audit_row(garage):
    ws = garage
    car = create_vehicle(ws)
    assert patch(ws, car['id'], license_plate_number=car['license_plate_number']).json() == car
    rows = db(ws, "SELECT action,actor_id,old_row,new_row FROM audit_log WHERE entity='vehicles' ORDER BY id")
    assert len(rows) == 2
    assert rows[-1][:2] == ('UPDATE', ws.admin_id) and rows[-1][2] == rows[-1][3]


def test_odometer_barrier_survives_orm_and_available_prices_remain_exact(garage):
    ws = garage
    car = create_vehicle(ws)
    before = state(ws)
    with pytest.raises(IntegrityError) as error:
        with operation(ws.client.app.state.vehicles.session_factory, ws.admin_id) as session:
            session.get(Vehicle, car['id']).kilometrage -= 1
    assert error.value.orig.sqlstate == '23514'
    assert state(ws) == before
    db(ws, "UPDATE tariffs SET unit_rate=999999999999.99")
    response = ws.client.get('/vehicles/available', headers=ws.client_headers)
    assert response.status_code == 200
    assert response.json()['items'][0]['tariffs'][0]['unit_rate'] == '999999999999.99'


def test_populated_baseline_repeats_preserve_fleet_and_support_crud(deployment):
    with populated_baseline(deployment) as (settings, conn, factory):
        actor = conn.execute("""INSERT INTO users(full_name,birth_date,phone,email,password_hash,role,verification_status)
            VALUES ('Admin','1990-01-01','+79000000011','admin@example.test','disabled','admin',NULL)
            RETURNING id""").fetchone()[0]
        catalog, vehicles = Catalog(settings, factory), Vehicles(settings, factory)
        vehicles.create(actor, VehicleRequest.model_validate(vehicle_data(1, fuel_level=14)))

        def snapshot():
            return {table: conn.execute(sql.SQL('SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM {} t')
                                        .format(sql.Identifier(table))).fetchone()[0]
                    for table in ('brands', 'models', 'vehicles', 'rentals', 'maintenance', 'audit_log', 'users')}

        before = snapshot()
        for _ in range(3):
            prepare_database(settings.schema, settings.password)
            assert snapshot() == before
            with psycopg.connect(**settings.connection_kwargs()) as backend:
                assert backend.execute('SELECT to_regprocedure(%s)',
                    (settings.schema + '.create_vehicle(bigint,bigint,text,text,integer,text,integer,integer,timestamptz)',)).fetchone() == (None,)
        brand = catalog.save_brand(actor, BrandRequest(name='After repeat'))
        model = catalog.save_model(actor, ModelRequest(brand_id=brand['id'], name='New model', category='B'))
        created = vehicles.create(actor, VehicleRequest.model_validate(vehicle_data(model['id'], fuel_level=14)))
        assert created['status'] == 'maintenance'
        assert conn.execute('SELECT count(*) FROM maintenance WHERE vehicle_id=%s', (created['id'],)).fetchone() == (1,)
