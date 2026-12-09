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


def is_ready(settings):
    expected = {ACL_VERSION} | set(MIGRATIONS) | {version for version, _ in FUNCTION_UPDATES}
    try:
        with psycopg.connect(**settings.connection_kwargs(), autocommit=True) as conn:
            rows = conn.execute(sql.SQL("SELECT version FROM {}.schema_migrations").format(
                sql.Identifier(settings.schema))).fetchall()
            return expected.issubset({row[0] for row in rows})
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
    """Commit the entire operation; replay only transactions PostgreSQL aborted."""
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
            conflict = (FUNCTION_CONFLICTS.get(name, {}).get(error.diag.constraint_name)
                        if error.sqlstate == "23505" else None)
            if error.sqlstate not in {"40001", "40P01"} and conflict is None:
                raise
            if attempt == 2:
                if conflict is not None:
                    field = {"KEY_REUSED": "request_key", "ACTIVE_RENTAL": "actor_id",
                             "VEHICLE_UNAVAILABLE": "vehicle_id"}[conflict]
                    raise ApiError(409, conflict, field=field) from None
                raise ApiError(503, "TEMPORARILY_UNAVAILABLE") from None
            time.sleep(0.025 * (attempt + 1))
