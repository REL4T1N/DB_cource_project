import pytest
from db import SQL


def test_migration_preserves_service(check):
    sql = "INSERT INTO services(name,price) VALUES ('Кресло',80);\n"
    sql += (SQL / "05_migration.sql").read_text(encoding="utf-8")
    assert check(sql+"\nSELECT id,name,price,enabled FROM services;",controls=False,migrated=False)=="1|Кресло|80.00|t"


@pytest.mark.parametrize("bad_sql",[
    "UPDATE vehicles SET fuel_level=14 WHERE id=1",
    "UPDATE rentals SET end_time=start_time-interval '1 second' WHERE id=1",
    "INSERT INTO driving_licenses(user_id,driving_license_id,issue_date,expiration_date) VALUES(1,'X','2025-01-02','2025-01-01')",
    "UPDATE users SET verification_status=NULL WHERE id=1",
    "UPDATE rentals SET end_km=NULL WHERE id=1",
    "INSERT INTO payments(rental_id,amount,status,attempted_at,request_key) VALUES(1,300,'succeeded',now(),gen_random_uuid())"
])
def test_constraints(check,bad_sql):
    with pytest.raises(RuntimeError,match="violates|нарушает"):
        # Exercise the original CHECKs without the completed-rental trigger masking them.
        check(bad_sql+";", migrated=False)


def test_no_two_active_rentals(check):
    statement = """INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,status,start_km,start_fuel,
        billing_mode,unit_rate,start_key,start_payload) VALUES(1,1,1,now(),'active',60,50,'minute',10,gen_random_uuid(),'{}');"""
    with pytest.raises(RuntimeError,match="violates|нарушает"):
        check(statement+statement)


def test_fuel_boundary(check):
    assert check("UPDATE vehicles SET fuel_level=15; SELECT count(*) FROM v_available_vehicles;")=="1"
