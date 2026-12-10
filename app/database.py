"""Readiness and committed business operations use the restricted LOGIN."""
import json
import time
from decimal import Decimal
from functools import partial

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import set_json_loads

from app.errors import ApiError

from scripts.migrate import ACL_VERSION, FUNCTION_UPDATES, MIGRATIONS
from scripts.retired_functions import RETIRED_NAMES


def is_ready(settings):
    expected = {ACL_VERSION} | set(MIGRATIONS) | {version for version, _ in FUNCTION_UPDATES}
    try:
        with psycopg.connect(**settings.connection_kwargs(), autocommit=True) as conn:
            rows = conn.execute(sql.SQL("SELECT version FROM {}.schema_migrations").format(
                sql.Identifier(settings.schema))).fetchall()
            if not expected.issubset({row[0] for row in rows}):
                return False
            return not conn.execute("""SELECT EXISTS(SELECT FROM pg_proc
                WHERE pronamespace=%s::regnamespace AND proname=ANY(%s))""",
                (settings.schema, list(RETIRED_NAMES))).fetchone()[0]
    except psycopg.Error:
        # A readiness response must not expose SQL, credentials or connection details.
        return False


START_CONFLICTS = {
    "rentals_user_id_start_key_key": "KEY_REUSED",
    "one_active_client": "ACTIVE_RENTAL",
    "one_active_vehicle": "VEHICLE_UNAVAILABLE",
}

FUNCTION_CONFLICTS = {
    "start_rental": START_CONFLICTS,
    "finish_rental": {
        "rentals_user_id_finish_key_key": "KEY_REUSED",
        "payments_rental_id_request_key_key": "KEY_REUSED",
    },
    "open_maintenance": {"maintenance_opened_by_open_key_key": "KEY_REUSED"},
    "close_maintenance": {"maintenance_closed_by_close_key_key": "KEY_REUSED"},
    "retry_payment": {"payments_rental_id_request_key_key": "KEY_REUSED"},
}


def call_function(settings, name, parameters):
    """Call a retained SQL report; retry only transactions PostgreSQL aborted."""
    if name not in {'report_monthly_revenue', 'report_current_debts', 'report_analytics'}:
        raise ValueError('Only retained SQL reports may use this entry point')
    statement = sql.SQL("SELECT * FROM {}.{}({})").format(
        sql.Identifier(settings.schema), sql.Identifier(name),
        sql.SQL(",").join(sql.Placeholder() for _ in parameters))
    for attempt in range(3):
        try:
            with psycopg.connect(**settings.connection_kwargs(), row_factory=dict_row) as conn:
                set_json_loads(partial(json.loads, parse_float=Decimal), conn)
                conn.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
                result = conn.execute(statement, parameters).fetchone()
            return result
        except psycopg.Error as error:
            if error.sqlstate not in {"40001", "40P01"}:
                raise
            if attempt == 2:
                raise ApiError(503, "TEMPORARILY_UNAVAILABLE") from None
            time.sleep(0.025 * (attempt + 1))
