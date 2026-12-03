import os
import uuid
import pytest
from db import run
from import_vehicles import import_csv, HEADER
from migrate import FUNCTION_UPDATES, MIGRATIONS, migrate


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
        assert run("SELECT count(*) FROM schema_migrations;",tuples=True).strip()==str(len(MIGRATIONS) + len(FUNCTION_UPDATES))
    finally:
        run(f"DROP SCHEMA {schema} CASCADE;")
