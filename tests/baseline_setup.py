"""Isolated, populated baseline for repeat/setup contracts; no historical SQL."""
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql

from app.transactions import make_session_factory
from scripts.manage_db import prepare_database, OWNER


@contextmanager
def populated_baseline(settings):
    settings = replace(settings, schema='baseline_contract_' + uuid4().hex)
    prepare_database(settings.schema, settings.password)
    factory = make_session_factory(settings)
    try:
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL('SET search_path={}').format(sql.Identifier(settings.schema)))
            with conn.transaction():
                conn.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(OWNER)))
                conn.execute((Path(__file__).parent / 'control.sql').read_text(encoding='utf-8'))
            yield settings, conn, factory
    finally:
        factory.kw['bind'].dispose()
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(settings.schema)))
