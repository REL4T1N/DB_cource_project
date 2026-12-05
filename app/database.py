"""Readiness uses the same restricted LOGIN as subsequent HTTP operations."""
import psycopg
from psycopg import sql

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
