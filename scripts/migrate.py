"""Install the immutable baseline and ordered updates; validate completed history."""
import psycopg
from psycopg import sql
import sys
import hashlib
import json

if __package__:
    from .db import SQL
    from .retired_functions import RETIRED_NAMES
else:
    from db import SQL
    from retired_functions import RETIRED_NAMES

BASELINE_VERSION = 'baseline_v1'
ACL_VERSION = 'backend_acl_v2'
BASELINE_FILES = (
    'baseline/01_schema.sql', 'baseline/02_constraints.sql',
    'baseline/03_indexes.sql', 'baseline/04_views.sql',
    'baseline/05_triggers_and_audit.sql', 'baseline/06_report_functions.sql',
    'baseline/07_initial_settings.sql',
)
ACL_FILE = 'permissions/backend.sql'
SCHEMA_MARKER = 'baseline_v1_installed'
ACL_MARKER = 'backend_acl_v1_installed'
HISTORY_VERSION = '0001_migration_history'
HISTORY_MARKER = 'migration_history_v1_installed'
# Append releases in order. Never edit a released baseline or migration.
MIGRATIONS = (
    (HISTORY_VERSION, 'migrations/0001_migration_history.sql'),
    ('0002_services_enabled', 'migrations/0002_services_enabled.sql'),
    ('0003_derived_distance', 'migrations/0003_derived_distance.sql'),
)
BASELINE_DIGEST = 'b161ae47d2ef49d9b03446d5a8d657600cf778deffeaf7944427ea008bdaa045'
# Previous full ACL snapshots need only their immutable digest, not executable SQL.
ACL_RELEASES = (('backend_acl_v1', 'bb414691ba15eeeeed461a384173fa2dc5fe358875a6cc715de5cda9056a7775'),
                ('backend_acl_v2', '97ac57da7907e48dc8901188b85f36d2eeb727720550ca7a4c18edd995dc1c9b'))


class MigrationStateError(RuntimeError):
    """The schema cannot safely be prepared by this application version."""


def read_sql(filename):
    try:
        return (SQL / filename).read_text(encoding='utf-8-sig')
    except (OSError, UnicodeError) as error:
        raise MigrationStateError('Missing SQL source; use a complete application release') from error


def file_checksum(filename):
    return hashlib.sha256(read_sql(filename).encode()).hexdigest()


def baseline_checksum():
    contents = [[name, read_sql(name)] for name in BASELINE_FILES]
    return hashlib.sha256(json.dumps(contents, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()


def expected_checksums():
    versions = [v for v, _ in MIGRATIONS]
    acl_versions = [v for v, _ in ACL_RELEASES]
    if (not versions or versions[0] != HISTORY_VERSION or versions != sorted(set(versions))
            or not acl_versions or acl_versions[0] != 'backend_acl_v1'
            or len(set(acl_versions)) != len(acl_versions)
            or acl_versions[-1] != ACL_VERSION
            or len({filename for _, filename in MIGRATIONS}) != len(MIGRATIONS)
            or set(versions).intersection({BASELINE_VERSION, *acl_versions})
            or BASELINE_VERSION in acl_versions):
        raise MigrationStateError('Invalid migration or ACL manifest')
    for _, filename in MIGRATIONS:
        if not filename.startswith('migrations/') or '..' in filename.split('/') or '\\' in filename:
            raise MigrationStateError('Migration files must be inside sql/migrations')
    if baseline_checksum() != BASELINE_DIGEST:
        raise MigrationStateError('Changed baseline SQL; restore the released baseline')
    if file_checksum(ACL_FILE) != dict(ACL_RELEASES)[ACL_VERSION]:
        raise MigrationStateError('Changed ACL SQL; publish a new ACL version')
    return {BASELINE_VERSION: BASELINE_DIGEST,
            **{v: file_checksum(filename) for v, filename in MIGRATIONS}, **dict(ACL_RELEASES)}


def inspect_database(conn, schema):
    """Read only the configured namespace; a missing ledger never means empty."""
    relations = {row[0] for row in conn.execute(
        'SELECT relname FROM pg_class WHERE relnamespace=%s::regnamespace', (schema,))}
    routines = {row[0] for row in conn.execute(
        'SELECT proname FROM pg_proc WHERE pronamespace=%s::regnamespace', (schema,))}
    objects = conn.execute("""SELECT EXISTS(SELECT FROM pg_depend
        WHERE refclassid='pg_namespace'::regclass AND refobjid=%s::regnamespace)""",
        (schema,)).fetchone()[0]
    if not relations and not routines and not objects:
        return 'empty', None
    if 'schema_migrations' not in relations:
        raise MigrationStateError('Missing migration history; restore the ledger from backup')
    versions = {row[0] for row in conn.execute(sql.SQL('SELECT version FROM {}.schema_migrations')
                                             .format(sql.Identifier(schema)))}
    markers = dict(conn.execute(
        "SELECT conname,obj_description(oid,'pg_constraint') FROM pg_constraint "
        'WHERE conrelid=to_regclass(%s) AND conname=ANY(%s)',
        (f'{schema}.users', [SCHEMA_MARKER, ACL_MARKER, HISTORY_MARKER, 'orm_cutover_55'])).fetchall())
    if routines.intersection(RETIRED_NAMES):
        raise MigrationStateError('Incompatible schema: retired functions are present')
    if SCHEMA_MARKER in markers or ACL_MARKER in markers or BASELINE_VERSION in versions:
        if (SCHEMA_MARKER not in markers or BASELINE_VERSION not in versions
                or 'orm_cutover_55' not in markers):
            raise MigrationStateError('Incomplete baseline migration history; restore from backup')
        known = {BASELINE_VERSION, *(v for v, _ in MIGRATIONS), *(v for v, _ in ACL_RELEASES)}
        if versions - known:
            raise MigrationStateError('Unknown migration history; use the matching application version')
        checksums = expected_checksums()
        if HISTORY_MARKER not in markers:
            # One-time upgrade of a genuine phase 1/2 baseline, never historical 55/56.
            if versions - {BASELINE_VERSION, 'backend_acl_v1'} or (
                    ('backend_acl_v1' in versions) != (ACL_MARKER in markers)):
                raise MigrationStateError('Incomplete baseline migration history; restore from backup')
            history = {'baseline': BASELINE_DIGEST, 'migrations': [],
                       'acl': [['backend_acl_v1', checksums['backend_acl_v1']]]
                              if 'backend_acl_v1' in versions else [],
                       'acl_schema': BASELINE_VERSION if 'backend_acl_v1' in versions else None}
            return 'upgrade_required', history
        try:
            history = json.loads(markers[HISTORY_MARKER])
            if set(history) != {'baseline', 'migrations', 'acl', 'acl_schema'}:
                raise ValueError
            for key in ('migrations', 'acl'):
                if not isinstance(history[key], list) or any(
                        not isinstance(item, list) or len(item) != 2
                        or not all(isinstance(value, str) for value in item) for item in history[key]):
                    raise ValueError
            migration_ids = [v for v, _ in history['migrations']]
            acl_ids = [v for v, _ in history['acl']]
            expected_ids = [v for v, _ in MIGRATIONS]
            acl_order = [v for v, _ in ACL_RELEASES]
            if (not migration_ids or migration_ids != expected_ids[:len(migration_ids)]
                    or len(set(acl_ids)) != len(acl_ids)
                    or acl_ids != [v for v in acl_order if v in acl_ids]
                    or versions != {BASELINE_VERSION, *migration_ids, *acl_ids}
                    or bool(acl_ids) != (ACL_MARKER in markers)
                    or (not acl_ids and history['acl_schema'] is not None)
                    or (acl_ids and history['acl_schema'] not in [BASELINE_VERSION, *migration_ids])):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise MigrationStateError('Incomplete baseline migration history or completion marker; restore from backup') from None
        if (history['baseline'] != checksums[BASELINE_VERSION]
                or any(checksums.get(v) != digest for v, digest in history['migrations'] + history['acl'])):
            raise MigrationStateError('Changed applied SQL or migration history; restore the matching release')
        if len(migration_ids) != len(MIGRATIONS):
            return 'upgrade_required', history
        if not acl_ids:
            return 'schema_only', history
        if acl_ids[-1] != ACL_VERSION or history['acl_schema'] != migration_ids[-1]:
            return 'acl_pending', history
        return 'baseline', history
    raise MigrationStateError('Historical or unsupported migration history; transition is not supported. '
                              'Use a separate empty schema or a database originally created from baseline')


def database_state(conn, schema):
    return inspect_database(conn, schema)[0]


def write_history(conn, schema, history):
    # Catalog comments are readable by the restricted LOGIN without widening ACL.
    conn.execute(sql.SQL('COMMENT ON CONSTRAINT {} ON {}.users IS {}').format(
        sql.Identifier(HISTORY_MARKER), sql.Identifier(schema),
        sql.Literal(json.dumps(history, sort_keys=True, separators=(',', ':')))))


def apply_acl(conn, schema):
    """The caller holds the transaction lock and owns the configured schema."""
    state, history = inspect_database(conn, schema)
    if state not in {'schema_only', 'acl_pending', 'baseline'}:
        raise MigrationStateError('Current ACL requires all schema migrations')
    conn.execute(read_sql(ACL_FILE))
    if not history['acl']:
        conn.execute(sql.SQL('ALTER TABLE {}.users ADD CONSTRAINT {} CHECK (id IS NOT NULL)').format(
            sql.Identifier(schema), sql.Identifier(ACL_MARKER)))
    if ACL_VERSION not in dict(history['acl']):
        conn.execute('INSERT INTO schema_migrations(version,applied_at) VALUES (%s,clock_timestamp())', (ACL_VERSION,))
        history['acl'].append([ACL_VERSION, dict(ACL_RELEASES)[ACL_VERSION]])
    history['acl_schema'] = MIGRATIONS[-1][0]
    write_history(conn, schema, history)
    if database_state(conn, schema) != 'baseline':
        raise MigrationStateError('Current ACL did not complete successfully')


def migrate():
    with psycopg.connect() as conn:
        conn.execute('SELECT pg_advisory_xact_lock(7812510601)')
        conn.execute("SET LOCAL TIME ZONE 'Europe/Moscow'")
        schema = conn.execute('SELECT current_schema()').fetchone()[0]
        state, history = inspect_database(conn, schema)
        checksums = expected_checksums()
        if state == 'empty':
            for filename in BASELINE_FILES:
                conn.execute(read_sql(filename))
            conn.execute('INSERT INTO schema_migrations(version,applied_at) VALUES (%s,clock_timestamp())',
                         (BASELINE_VERSION,))
            history = {'baseline': BASELINE_DIGEST, 'migrations': [], 'acl': [], 'acl_schema': None}
        for version, filename in MIGRATIONS[len(history['migrations']):]:
            conn.execute(read_sql(filename))
            conn.execute('INSERT INTO schema_migrations(version,applied_at) VALUES (%s,clock_timestamp())', (version,))
            history['migrations'].append([version, checksums[version]])
            write_history(conn, schema, history)
        database_state(conn, schema)


if __name__ == '__main__':
    try:
        migrate()
    except MigrationStateError as error:
        print('Migration state error: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
    print('Schema is up to date.')
