"""Install the current baseline; never replay the historical migration chain."""
import psycopg
from psycopg import sql
import sys

if __package__:
    from .db import SQL
    from .legacy_schema import MIGRATIONS, FUNCTION_UPDATES, LEGACY_REQUIRED, LEGACY_OPTIONAL_ACL
    from .retired_functions import RETIRED_NAMES
else:
    from db import SQL
    from legacy_schema import MIGRATIONS, FUNCTION_UPDATES, LEGACY_REQUIRED, LEGACY_OPTIONAL_ACL
    from retired_functions import RETIRED_NAMES

BASELINE_VERSION = 'baseline_v1'
ACL_VERSION = 'backend_acl_v1'
BASELINE_FILES = (
    'baseline/01_schema.sql', 'baseline/02_constraints.sql',
    'baseline/03_indexes.sql', 'baseline/04_views.sql',
    'baseline/05_triggers_and_audit.sql', 'baseline/06_report_functions.sql',
    'baseline/07_initial_settings.sql',
)
ACL_FILE = 'permissions/backend.sql'
SCHEMA_MARKER = 'baseline_v1_installed'
ACL_MARKER = 'backend_acl_v1_installed'


class MigrationStateError(RuntimeError):
    """The schema cannot safely be prepared by this application version."""


def database_state(conn, schema):
    """Read only the configured namespace; a missing ledger never means empty."""
    relations = {row[0] for row in conn.execute(
        'SELECT relname FROM pg_class WHERE relnamespace=%s::regnamespace', (schema,))}
    routines = {row[0] for row in conn.execute(
        'SELECT proname FROM pg_proc WHERE pronamespace=%s::regnamespace', (schema,))}
    objects = conn.execute("""SELECT EXISTS(SELECT FROM pg_depend
        WHERE refclassid='pg_namespace'::regclass AND refobjid=%s::regnamespace)""",
        (schema,)).fetchone()[0]
    if not relations and not routines and not objects:
        return 'empty'
    if 'schema_migrations' not in relations:
        raise MigrationStateError('Missing migration history; restore the ledger from backup')
    versions = {row[0] for row in conn.execute(sql.SQL('SELECT version FROM {}.schema_migrations')
                                             .format(sql.Identifier(schema)))}
    markers = {row[0] for row in conn.execute(
        'SELECT conname FROM pg_constraint WHERE conrelid=to_regclass(%s) AND conname=ANY(%s)',
        (f'{schema}.users', [SCHEMA_MARKER, ACL_MARKER, 'orm_cutover_55']))}
    if routines.intersection(RETIRED_NAMES):
        raise MigrationStateError('Incompatible schema: retired functions are present')
    if SCHEMA_MARKER in markers or ACL_MARKER in markers or versions.intersection({BASELINE_VERSION, ACL_VERSION}):
        if (SCHEMA_MARKER not in markers or BASELINE_VERSION not in versions
                or 'orm_cutover_55' not in markers
                or ((ACL_VERSION in versions) != (ACL_MARKER in markers))):
            raise MigrationStateError('Incomplete baseline migration history; restore from backup')
        if versions - {BASELINE_VERSION, ACL_VERSION}:
            raise MigrationStateError('Unknown migration history; use the matching application version')
        return 'baseline' if ACL_VERSION in versions else 'schema_only'
    # Phase 1 compatibility only; adoption/structural validation follows in phase 2.
    if LEGACY_REQUIRED.issubset(versions) and 'orm_cutover_55' in markers:
        if versions - LEGACY_REQUIRED - LEGACY_OPTIONAL_ACL:
            raise MigrationStateError('Unknown migration history; use the matching application version')
        return 'legacy'
    raise MigrationStateError('Unsupported or incomplete migration history; expected empty schema or completed 55/56')


def migrate():
    with psycopg.connect() as conn:
        conn.execute('SELECT pg_advisory_xact_lock(7812510601)')
        conn.execute("SET LOCAL TIME ZONE 'Europe/Moscow'")
        schema = conn.execute('SELECT current_schema()').fetchone()[0]
        state = database_state(conn, schema)
        if state != 'empty':
            return
        for filename in BASELINE_FILES:
            conn.execute((SQL / filename).read_text(encoding='utf-8'))
        conn.execute('INSERT INTO schema_migrations(version,applied_at) VALUES (%s,clock_timestamp())',
                     (BASELINE_VERSION,))
        if database_state(conn, schema) != 'schema_only':
            raise MigrationStateError('Baseline did not complete successfully')


if __name__ == '__main__':
    try:
        migrate()
    except MigrationStateError as error:
        print('Migration state error: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
    print('Schema is up to date.')
