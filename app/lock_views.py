"""Columns exposed by the SQL-owned row-lock projections in migration 41."""
from sqlalchemy import Column, MetaData, Table, select

from app.orm import Base, SCHEMA


def projection(name, *fields):
    source = Base.metadata.tables[f'{SCHEMA}.{name}']
    return Table(f'lock_{name}', MetaData(), *(Column(f, source.c[f].type) for f in fields),
                 schema=SCHEMA)


users = projection('users', 'id', 'role', 'birth_date', 'verification_status')
driving_licenses = projection('driving_licenses', 'id', 'user_id', 'issue_date', 'expiration_date')
license_categories = projection('license_categories', 'license_id', 'category')
models = projection('models', 'id', 'category')
tariffs = projection('tariffs', 'id', 'enabled', 'billing_mode', 'unit_rate')
services = projection('services', 'id', 'enabled', 'price')
promocodes = projection('promocodes', 'id', 'code', 'enabled', 'percent', 'valid_from', 'valid_until')


def lock_client(session, actor_id):
    return session.execute(select(users).where(users.c.id == actor_id).with_for_update()).one_or_none()


def shared(session, relation, predicate):
    return session.execute(select(relation).where(predicate).with_for_update(read=True)).one_or_none()
