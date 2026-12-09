"""Transaction boundary for Python operations."""
from contextlib import contextmanager
import time

import psycopg
from sqlalchemy import create_engine, text
from sqlalchemy.pool import QueuePool
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import DBAPIError

from app.config import schema_name
from app.orm import SCHEMA
from app.database import FUNCTION_CONFLICTS
from app.errors import ApiError


def make_session_factory(settings, *, poolclass=QueuePool):
    """One engine per application. The HTTP factory uses NullPool for per-operation connections.

    Reuse libpq settings, including search_path/timezone/timeout, without building
    a password-bearing URL. ORM table names are explicitly schema qualified.
    """
    schema_name(settings.schema)
    engine = create_engine(
        'postgresql+psycopg://',
        creator=lambda: psycopg.connect(**settings.connection_kwargs()),
        poolclass=poolclass, isolation_level='READ COMMITTED', hide_parameters=True,
        execution_options={'schema_translate_map': {SCHEMA: settings.schema}},
    )
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def anonymous_operation(session_factory):
    """Explicit transaction for registration/operator work, without an actor.

    Authenticated commands must continue to use operation(), which rejects a
    missing identity. Clear local context even when a pooled connection is used.
    """
    with session_factory.begin() as session:
        session.execute(text("SELECT set_config('app.actor_id', '', true)"))
        yield session


def run_anonymous_operation(session_factory, service, *args):
    """Retry only aborted transactions; return only after successful COMMIT."""
    for attempt in range(3):
        try:
            with anonymous_operation(session_factory) as session:
                result = service(session, *args)
            return result
        except DBAPIError as error:
            if getattr(error.orig, 'sqlstate', None) not in {'40001', '40P01'}:
                raise
            if attempt == 2:
                raise ApiError(503, 'TEMPORARILY_UNAVAILABLE') from None
            time.sleep(0.025 * (attempt + 1))


@contextmanager
def operation(session_factory, actor_id):
    """Yield one Session, commit on exit, rollback on any error (including commit).

    actor_id comes from verified authentication. The service must not commit,
    rollback, start another transaction, or return/serialize a response inside
    this block. Build a value result inside; return it only after successful exit.
    No retries here: retry the entire operation with its original idempotency key.
    """
    if type(actor_id) is not int or not 0 < actor_id <= 9223372036854775807:
        raise ValueError('actor_id must be a positive bigint')
    with session_factory.begin() as session:
        session.execute(text("SELECT set_config('app.actor_id', :actor, true)"),
                        {'actor': str(actor_id)})
        yield session


def run_operation(session_factory, actor_id, name, service, *args):
    """Commit before returning; retry known conflicts as whole fresh transactions.

    Other constraints and technical failures propagate after rollback. In
    particular, an unexpected successful-payment uniqueness violation is not
    masked as a business rejection. The idempotency key stays in args unchanged.
    """
    for attempt in range(3):
        try:
            with operation(session_factory, actor_id) as session:
                result = service(session, actor_id, *args)
            return result
        except DBAPIError as error:
            state = getattr(error.orig, 'sqlstate', None)
            constraint = getattr(getattr(error.orig, 'diag', None), 'constraint_name', None)
            conflict = FUNCTION_CONFLICTS.get(name, {}).get(constraint) if state == '23505' else None
            if conflict is None and state not in {'40001', '40P01'}:
                raise
            if attempt == 2:
                if conflict is not None:
                    raise ApiError(409, conflict, field='request_key') from None
                raise ApiError(503, 'TEMPORARILY_UNAVAILABLE') from None
            time.sleep(0.025 * (attempt + 1))
