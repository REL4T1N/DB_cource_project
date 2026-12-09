"""Opt-in, reversible privileges; never called by the normal migration runner."""
import argparse
import os
import sys

import psycopg
from psycopg import sql

from app.config import ConfigurationError, schema_name
from app.experiment_permissions import OPERATIONS
from scripts.manage_db import OWNER, API


def configure(schema, *, enable):
    schema_name(schema)
    with psycopg.connect() as conn:
        conn.execute('SELECT pg_advisory_xact_lock(7812510600)')
        conn.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(OWNER)))
        # Validate all five before changing anything. A failure rolls back the entire command.
        routines = []
        for signature in OPERATIONS:
            routine = conn.execute('''SELECT p.oid::regprocedure::text, pg_get_userbyid(p.proowner)
                FROM pg_proc p WHERE p.oid=to_regprocedure(%s)''', (f'{schema}.{signature}',)).fetchone()
            if routine is None or routine[1] != OWNER:
                raise ConfigurationError('All five legacy operations must exist and belong to carsharing_owner')
            routines.append(sql.SQL(routine[0]))  # PostgreSQL formats and quotes regprocedure identifiers.
        for routine in routines:
            conn.execute(sql.SQL('REVOKE EXECUTE ON FUNCTION {} FROM PUBLIC, {}').format(
                routine, sql.Identifier(API)))
            if enable:
                conn.execute(sql.SQL('ALTER FUNCTION {} SECURITY DEFINER').format(routine))
                conn.execute(sql.SQL('ALTER FUNCTION {} SET search_path = pg_catalog, {}, pg_temp').format(
                    routine, sql.Identifier(schema)))
                conn.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {} TO {}').format(routine, sql.Identifier(API)))
            else:
                conn.execute(sql.SQL('ALTER FUNCTION {} SECURITY INVOKER').format(routine))
                conn.execute(sql.SQL('ALTER FUNCTION {} RESET search_path').format(routine))


def main():
    parser = argparse.ArgumentParser(description='EXPERIMENT ONLY: enable/disable legacy SQL operations')
    parser.add_argument('mode', choices=('enable', 'disable'))
    args = parser.parse_args()
    try:
        configure(os.environ.get('DB_SCHEMA', ''), enable=args.mode == 'enable')
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except psycopg.Error:
        print('Experiment permissions failed; transaction rolled back. Check operator PG*, schema, '
              'migrations and ownership. No credentials are printed.', file=sys.stderr)
        return 1
    print(f'Experimental SQL permissions: {args.mode}.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
