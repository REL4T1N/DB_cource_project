"""Read-only preflight for the deliberately separate legacy SQL experiment."""
import psycopg
from psycopg import sql

from app.config import ConfigurationError

OPERATIONS = (
    'start_rental(bigint,bigint,bigint,bigint[],text,uuid)',
    'finish_rental(bigint,bigint,integer,smallint,uuid)',
    'retry_payment(bigint,bigint,uuid)',
    'open_maintenance(bigint,bigint,text,uuid)',
    'close_maintenance(bigint,bigint,integer,smallint,uuid)',
)


def require_experiment_permissions(settings):
    try:
        with psycopg.connect(**settings.connection_kwargs()) as conn:
            for signature in OPERATIONS:
                qualified = f'{settings.schema}.{signature}'
                row = conn.execute('''SELECT p.prosecdef, p.proconfig,
                    pg_get_userbyid(p.proowner), has_function_privilege(current_user,p.oid,'EXECUTE')
                    FROM pg_proc p WHERE p.oid=to_regprocedure(%s)''', (qualified,)).fetchone()
                expected = f'search_path=pg_catalog, {settings.schema}, pg_temp'
                if row != (True, [expected], 'carsharing_owner', True):
                    raise ConfigurationError('Legacy SQL experiment is not prepared. Run '
                        'python -m scripts.experiment_permissions enable with operator PG* and DB_SCHEMA; '
                        'see docs/p2_v0_v1_experiment.md. Normal API: app.main:create_app.')
    except psycopg.Error:
        raise ConfigurationError('Cannot check legacy SQL experiment permissions. Check DB_* connectivity '
                                 'and migrations; see docs/p2_v0_v1_experiment.md.') from None
