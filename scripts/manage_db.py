"""Explicit preparation and seed commands, using operator credentials only."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

import psycopg
from psycopg import sql

from app.config import ConfigurationError, schema_name
from scripts.migrate import ACL_FILE, ACL_VERSION, ACL_MARKER, database_state, MigrationStateError

ROOT = Path(__file__).resolve().parents[1]
OWNER = "carsharing_owner"
API = "carsharing_api"
BACKEND = "carsharing_backend"


def ensure_role(conn, name, *, login=False):
    row = conn.execute("""SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
        rolreplication, rolbypassrls FROM pg_roles WHERE rolname=%s""", (name,)).fetchone()
    if row is None:
        conn.execute(sql.SQL("CREATE ROLE {} {} NOSUPERUSER NOCREATEDB NOCREATEROLE "
                             "NOREPLICATION NOBYPASSRLS").format(
            sql.Identifier(name), sql.SQL("LOGIN" if login else "NOLOGIN")))
    elif row != (login, False, False, False, False, False):
        raise ConfigurationError("Existing deployment role has incompatible privileges")
    memberships = {r[0] for r in conn.execute("""SELECT parent.rolname FROM pg_auth_members m
        JOIN pg_roles parent ON parent.oid=m.roleid
        JOIN pg_roles child ON child.oid=m.member WHERE child.rolname=%s""", (name,))}
    if memberships - ({API} if login else set()):
        raise ConfigurationError("Existing deployment role has unexpected memberships")


def owner_environment(schema):
    env = dict(os.environ)
    env["PGOPTIONS"] = f"-c role={OWNER} -c search_path={schema} -c timezone=Europe/Moscow"
    return env


def run_script(filename, schema, *args):
    # Passwords remain in the subprocess environment, never command-line arguments.
    try:
        subprocess.run([sys.executable, str(ROOT / "scripts" / filename), *args],
                       env=owner_environment(schema), check=True, capture_output=True)
    except subprocess.CalledProcessError as error:
        # Only application-authored state errors cross the CLI boundary.
        # SQL/server diagnostics still take the existing sanitized error path.
        message = error.stderr.decode('utf-8', 'replace').strip()
        prefix = 'Migration state error: '
        if filename == 'migrate.py' and message.startswith(prefix) and '\n' not in message:
            raise MigrationStateError(message[len(prefix):]) from None
        raise


def prepare_database(schema, password):
    schema_name(schema)
    if not password or not password.strip():
        raise ConfigurationError("API_DB_PASSWORD is required")
    with psycopg.connect(autocommit=True, connect_timeout=5) as conn:
        # Keep role/schema preparation and migrations/ACL serial across setup commands.
        conn.execute("SELECT pg_advisory_lock(7812510600)")
        with conn.transaction():
            conn.execute('SELECT pg_advisory_xact_lock(7812510601)')
            ensure_role(conn, OWNER)
            ensure_role(conn, API)
            ensure_role(conn, BACKEND, login=True)
            existing = conn.execute("""SELECT r.rolname FROM pg_namespace n
                JOIN pg_roles r ON r.oid=n.nspowner WHERE n.nspname=%s""", (schema,)).fetchone()
            if existing and existing[0] != OWNER:
                raise ConfigurationError("Existing application schema has a different owner")
            conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(
                sql.Identifier(schema), sql.Identifier(OWNER)))
            owned = conn.execute("""SELECT EXISTS(
                SELECT FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner
                WHERE c.relnamespace=%s::regnamespace AND r.rolname=%s
                UNION ALL
                SELECT FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
                WHERE p.pronamespace=%s::regnamespace AND r.rolname=%s)""",
                (schema, BACKEND, schema, BACKEND)).fetchone()[0]
            if owned:
                raise ConfigurationError("Backend must not own application objects")
            operator_role = conn.execute('SELECT current_user').fetchone()[0]
            conn.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(OWNER)))
            database_state(conn, schema)
            conn.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(operator_role)))
            conn.execute(sql.SQL("ALTER ROLE {} INHERIT PASSWORD {}").format(
                sql.Identifier(BACKEND), sql.Literal(password)))
            conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(API), sql.Identifier(BACKEND)))
            database = conn.execute("SELECT current_database()").fetchone()[0]
            conn.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path = pg_catalog, {}, pg_temp").format(
                sql.Identifier(BACKEND), sql.Identifier(database), sql.Identifier(schema)))
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(database), sql.Identifier(BACKEND)))

        run_script("migrate.py", schema)
        with conn.transaction():
            conn.execute('SELECT pg_advisory_xact_lock(7812510601)')
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(OWNER)))
            conn.execute(sql.SQL("SET LOCAL search_path = {}").format(sql.Identifier(schema)))
            state = database_state(conn, schema)
            if state not in {'schema_only', 'baseline', 'legacy'}:
                raise ConfigurationError('Current ACL requires a completed schema')
            # One current snapshot, reapplied atomically. Never replay legacy
            # grants that revoke ORM rights or refer to retired functions.
            conn.execute((ROOT / 'sql' / ACL_FILE).read_text(encoding='utf-8-sig'))
            if state != 'legacy':
                if state == 'schema_only':
                    conn.execute(sql.SQL('ALTER TABLE users ADD CONSTRAINT {} CHECK (id IS NOT NULL)')
                                 .format(sql.Identifier(ACL_MARKER)))
                conn.execute('INSERT INTO schema_migrations(version,applied_at) VALUES (%s,clock_timestamp()) ON CONFLICT DO NOTHING',
                             (ACL_VERSION,))


def seed_demo(schema):
    schema_name(schema)
    run_script("generate_data.py", schema, "--profile", "demo", "--seed", "42")


def main():
    parser = argparse.ArgumentParser(description="Explicit database setup; never clears existing data")
    parser.add_argument("command", choices=("migrate", "seed-demo", "refresh-revenue"))
    args = parser.parse_args()
    try:
        schema = schema_name(os.environ.get("DB_SCHEMA", ""))
        if args.command == "migrate":
            prepare_database(schema, os.environ.get("API_DB_PASSWORD", ""))
        elif args.command == "seed-demo":
            seed_demo(schema)
        else:
            with psycopg.connect() as conn:
                conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(OWNER)))
                conn.execute(sql.SQL("REFRESH MATERIALIZED VIEW {}.mv_monthly_revenue").format(sql.Identifier(schema)))
    except (ConfigurationError, MigrationStateError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (psycopg.Error, subprocess.SubprocessError, OSError):
        print("Database command failed. Check connectivity, operator privileges and schema state; "
              "seed-demo requires an empty migrated database. No data reset was performed.", file=sys.stderr)
        return 1
    print("Database is prepared." if args.command == "migrate" else "Command completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
