"""Operator ORM transaction using libpq PG* settings, independently of API/JWT."""
from contextlib import contextmanager

import psycopg
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.orm import SCHEMA


@contextmanager
def operator_session(*, lock_key):
    engine = create_engine('postgresql+psycopg://', creator=psycopg.connect,
        poolclass=NullPool, isolation_level='READ COMMITTED', hide_parameters=True)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False).begin() as session:
            # Match the existing operator scripts while retaining role, search_path,
            # DateStyle, timeouts and the other libpq/PGOPTIONS connection settings.
            session.execute(text("SET LOCAL TIME ZONE 'Europe/Moscow'"))
            session.scalar(select(func.pg_advisory_xact_lock(lock_key)))
            schema = session.scalar(text("""SELECT n.nspname FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE c.oid=to_regclass('vehicles')"""))
            if schema is None:
                raise RuntimeError('Vehicles table is missing from the operator search_path')
            session.connection().execution_options(schema_translate_map={SCHEMA: schema})
            yield session
    finally:
        engine.dispose()
