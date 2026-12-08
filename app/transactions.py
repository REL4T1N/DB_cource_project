"""Opt-in transaction foundation; not connected to the HTTP application yet."""
from contextlib import contextmanager

import psycopg
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.config import schema_name
from app.orm import SCHEMA


def make_session_factory(settings):
    """One engine/pool per application lifetime; caller disposes factory.kw['bind'].

    Reuse libpq settings, including search_path/timezone/timeout, without building
    a password-bearing URL. ORM table names are explicitly schema qualified.
    """
    schema_name(settings.schema)
    engine = create_engine(
        'postgresql+psycopg://',
        creator=lambda: psycopg.connect(**settings.connection_kwargs()),
        isolation_level='READ COMMITTED', hide_parameters=True,
        execution_options={'schema_translate_map': {SCHEMA: settings.schema}},
    )
    return sessionmaker(bind=engine, expire_on_commit=False)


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
