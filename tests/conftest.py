from pathlib import Path
import sys
import uuid
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "scripts"))
from db import SQL, run
from reports import report_sql
from migrate import MIGRATIONS


@pytest.fixture
def check():
    """Каждая проверка создаёт отдельную схему внутри транзакции и в конце откатывает все изменения."""
    def execute(body, *, controls=True, migrated=True):
        name = "stage_test_" + uuid.uuid4().hex
        files = ["01_schema.sql","02_constraints.sql"]
        if migrated:
            files = MIGRATIONS
        script = "\n".join((SQL / f).read_text(encoding="utf-8") for f in files)
        data = (ROOT / "tests/control.sql").read_text(encoding="utf-8") if controls else ""
        return run(f"BEGIN; CREATE SCHEMA {name}; SET LOCAL search_path={name};\n"
                   + script+"\n"+data+"\n"+body+"\nROLLBACK;", tuples=True,
                   variables={"from_ts":"2025-01-01T00:00:00+03:00",
                              "to_ts":"2025-04-01T00:00:00+03:00","min_rentals":1}).strip()
    return execute
