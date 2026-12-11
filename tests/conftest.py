from pathlib import Path
import os
import sys
import uuid
import pytest
import psycopg
from psycopg import sql

from app.config import Settings
from app.transactions import make_session_factory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "scripts"))
from db import SQL, run
from reports import report_sql
from migrate import BASELINE_FILES, MIGRATIONS, migrate


def pytest_addoption(parser):
    parser.addoption('--demo', action='store_true',
                     help='Run the short demonstration of the nine core project scenarios')


def pytest_configure(config):
    config.addinivalue_line('markers', 'demo: short demonstration of a core project scenario')


def pytest_collection_modifyitems(config, items):
    if not config.getoption('--demo'):
        return
    selected, deselected = [], []
    for item in items:
        (selected if item.get_closest_marker('demo') else deselected).append(item)
    config.hook.pytest_deselected(items=deselected)
    items[:] = selected


@pytest.fixture
def check():
    """Каждая проверка создаёт отдельную схему внутри транзакции и в конце откатывает все изменения."""
    def execute(body, *, controls=True, triggers=True):
        name = "stage_test_" + uuid.uuid4().hex
        files = (*BASELINE_FILES, *(filename for _, filename in MIGRATIONS))
        if not triggers:
            files = tuple(f for f in files if f != 'baseline/05_triggers_and_audit.sql')
        script = "\n".join((SQL / f).read_text(encoding="utf-8") for f in files)
        data = (ROOT / "tests/control.sql").read_text(encoding="utf-8") if controls else ""
        return run(f"BEGIN; CREATE SCHEMA {name}; SET LOCAL search_path={name};\n"
                   + script+"\n"+data+"\n"+body+"\nROLLBACK;", tuples=True,
                   variables={"from_ts":"2025-01-01T00:00:00+03:00",
                              "to_ts":"2025-04-01T00:00:00+03:00","min_rentals":1}).strip()
    return execute


@pytest.fixture
def orm_database():
    name = 'p2_test_' + uuid.uuid4().hex
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(name)))
        try:
            # Use the same installer and ledger protocol as the application.
            with pytest.MonkeyPatch.context() as setup:
                setup.setenv('PGOPTIONS', (os.environ.get('PGOPTIONS', '') + f' -c search_path={name}').strip())
                migrate()
            with conn.transaction():
                conn.execute(sql.SQL('SET LOCAL search_path={}').format(sql.Identifier(name)))
                conn.execute((SQL.parent / 'tests/control.sql').read_text(encoding='utf-8'))
            settings = Settings(host=conn.info.host, port=conn.info.port,
                                database=conn.info.dbname, user=conn.info.user,
                                password=conn.info.password, schema=name, jwt_secret='test')
            factory = make_session_factory(settings)
            try:
                yield factory, settings
            finally:
                factory.kw['bind'].dispose()
        finally:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(name)))
