"""Readiness uses the same restricted LOGIN as subsequent HTTP operations."""
import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import time

from app.errors import ApiError

from scripts.migrate import FUNCTION_UPDATES, MIGRATIONS


def is_ready(settings):
    expected = set(MIGRATIONS) | {version for version, _ in FUNCTION_UPDATES}
    try:
        with psycopg.connect(**settings.connection_kwargs(), autocommit=True) as conn:
            rows = conn.execute(sql.SQL("SELECT version FROM {}.schema_migrations").format(
                sql.Identifier(settings.schema))).fetchall()
            return expected.issubset({row[0] for row in rows})
    except psycopg.Error:
        # A readiness response must not expose SQL, credentials or connection details.
        return False


def call_function(settings, name, parameters):
    """Commit the entire operation; replay only transactions PostgreSQL aborted."""
    statement = sql.SQL("SELECT * FROM {}.{}({})").format(
        sql.Identifier(settings.schema), sql.Identifier(name),
        sql.SQL(",").join(sql.Placeholder() for _ in parameters))
    for attempt in range(3):
        try:
            with psycopg.connect(**settings.connection_kwargs(), row_factory=dict_row) as conn:
                conn.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
                result = conn.execute(statement, parameters).fetchone()
            return result
        except psycopg.Error as error:
            if error.sqlstate not in {"40001", "40P01"}:
                raise
            if attempt == 2:
                raise ApiError(503, "TEMPORARILY_UNAVAILABLE") from None
            time.sleep(0.025 * (attempt + 1))
