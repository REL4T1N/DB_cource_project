"""Contract checks against a disposable migrated schema, never an application DB."""
from decimal import Decimal, localcontext
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest
from sqlalchemy import UniqueConstraint, inspect, select, text
from sqlalchemy.dialects.postgresql import DOMAIN
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.orm import Base, Service, Tariff, Vehicle
from app.pricing import calculate_price
from app.transactions import make_session_factory, operation
from db import SQL
from migrate import MIGRATIONS

D = Decimal


@pytest.fixture
def orm_database():
    name = 'p2_test_' + uuid4().hex
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(name)))
        try:
            # Run the real migrations, not ORM-generated DDL.
            with conn.transaction():
                conn.execute(sql.SQL('SET LOCAL search_path={}').format(sql.Identifier(name)))
                for filename in MIGRATIONS:
                    conn.execute((SQL / filename).read_text(encoding='utf-8'))
                conn.execute((SQL.parent / 'tests/control.sql').read_text(encoding='utf-8'))
            settings = Settings(host=conn.info.host, port=conn.info.port,
                                database=conn.info.dbname, user=conn.info.user,
                                password=conn.info.password, schema=name, jwt_secret='test')
            factory = make_session_factory(settings)
            try:
                yield factory, settings
            finally:
                factory.kw['bind'].dispose()
        finally:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(name)))


def test_orm_matches_migrated_schema(orm_database):
    factory, settings = orm_database
    engine = factory.kw['bind']
    expected_tables = {
        'users', 'driving_licenses', 'license_categories', 'models', 'vehicles',
        'tariffs', 'services', 'rentals', 'rental_services', 'payments',
        'promocodes', 'user_promocodes', 'maintenance',
    }
    tables = {mapper.local_table.name: mapper.local_table for mapper in Base.registry.mappers}
    assert tables.keys() == expected_tables
    with operation(factory, 1) as session:
        inspector = inspect(session.connection())
        for name, table in tables.items():
            actual = {c['name']: c for c in inspector.get_columns(name, schema=settings.schema)}
            assert actual.keys() == set(table.columns.keys()), name
            for column in table.columns:
                live = actual[column.name]
                live_type = live['type']
                if isinstance(live_type, DOMAIN):
                    # SQLAlchemy reflects a domain's base type without its typmod.
                    live_sql_type = session.scalar(text("""
                        SELECT format_type(t.typbasetype,t.typtypmod)
                        FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n
                          ON n.oid=t.typnamespace
                        WHERE n.nspname=:schema AND t.typname=:domain
                    """), {'schema': settings.schema, 'domain': live_type.name})
                else:
                    live_sql_type = str(live_type.compile(engine.dialect))
                mapped_sql_type = str(column.type.compile(engine.dialect))
                assert mapped_sql_type.lower().replace(' ', '') == live_sql_type.lower().replace(' ', ''), (name, column.name)
                assert column.nullable == live['nullable'], (name, column.name)
                assert (column.identity is not None) == ('identity' in live), (name, column.name)
                if column.identity is not None:
                    assert live['identity']['always'] is True
                if column.server_default is not None and column.identity is None:
                    # Text literals get ::text casts from the PostgreSQL catalog.
                    assert str(column.server_default.arg) == live['default'].removesuffix('::text')
            assert [c.name for c in table.primary_key] == inspector.get_pk_constraint(name, schema=settings.schema)['constrained_columns']
            mapped_unique = {tuple(c.name for c in constraint.columns)
                             for constraint in table.constraints if isinstance(constraint, UniqueConstraint)}
            assert mapped_unique == {tuple(c['column_names']) for c in inspector.get_unique_constraints(name, schema=settings.schema)}, name
            mapped_fk = {(tuple(c.parent.name for c in fk.elements),
                          fk.referred_table.name, tuple(c.column.name for c in fk.elements),
                          fk.ondelete, fk.onupdate) for fk in table.foreign_key_constraints}
            live_fk = {(tuple(fk['constrained_columns']), fk['referred_table'], tuple(fk['referred_columns']),
                        fk['options'].get('ondelete'), fk['options'].get('onupdate'))
                       for fk in inspector.get_foreign_keys(name, schema=settings.schema)}
            assert mapped_fk == live_fk, name
            # Exercise qualified SELECTs and psycopg adaptation for all mapped types.
            session.scalars(select(next(m.class_ for m in Base.registry.mappers
                                        if m.local_table is table))).all()
        assert isinstance(session.scalars(select(Tariff.unit_rate)).first(), Decimal)


# Expected prices are explicit business examples; SQL is an additional oracle.
@pytest.mark.parametrize('seconds,km,mode,rate,discount,services,expected', [
    ('0', 99, 'minute', '10', '0', '0', '10.00'),
    ('0.001', 0, 'minute', '10', '0', '0', '10.00'),
    ('60', 0, 'minute', '10', '0', '0', '10.00'),
    ('60.001', 0, 'minute', '10', '0', '0', '20.00'),
    ('120', 0, 'minute', '10', '0', '0', '20.00'),
    ('999', 0, 'km', '10', '0', '0', '0.00'),
    ('0', 3, 'km', '10', '10', '5', '32.00'),
    ('61', 100, 'minute', '9.99', '10', '2.345', '20.33'),
    ('60', 1, 'minute', '100', '100', '7.125', '7.13'),
    ('0', 1, 'km', '1.005', '0', '0', '1.01'),
    ('0', 3, 'km', '0.335', '0', '0', '1.01'),
    ('0', 1, 'km', '1.005', '50', '0.0025', '0.51'),
    ('0', 1, 'km', '123456789012345678901234567890.005', '0', '0',
     '123456789012345678901234567890.01'),
])
def test_price_boundaries(check, seconds, km, mode, rate, discount, services, expected):
    values = (D(seconds), km, mode, D(rate), D(discount), D(services))
    with localcontext() as context:
        context.prec = 6  # A caller's precision must not change money results.
        assert calculate_price(*values) == D(expected)
    sql_result = check(f"SELECT calculate_price({seconds},{km},'{mode}',{rate},{discount},{services});",
                       controls=False)
    assert D(sql_result) == D(expected)


@pytest.mark.parametrize('position,value,expected_name', [
    (0, None, 'elapsed_seconds'),
    (0, D('-1'), 'elapsed_seconds'),
    (0, D('NaN'), 'elapsed_seconds'),
    (0, D('Infinity'), 'elapsed_seconds'),
    (0, D('-Infinity'), 'elapsed_seconds'),
    (0, 0.1, 'elapsed_seconds'),
    (1, None, 'distance_km'),
    (1, -1, 'distance_km'),
    (1, D('1.5'), 'distance_km'),
    (1, True, 'distance_km'),
    (1, 2147483648, 'distance_km'),
    (2, None, 'billing_mode'),
    (2, 'hour', 'billing_mode'),
    (3, None, 'unit_rate'),
    (3, D(0), 'unit_rate'),
    (3, D(-1), 'unit_rate'),
    (3, D('NaN'), 'unit_rate'),
    (3, D('Infinity'), 'unit_rate'),
    (4, None, 'discount_pct'),
    (4, D(-1), 'discount_pct'),
    (4, D(101), 'discount_pct'),
    (4, D('NaN'), 'discount_pct'),
    (4, D('Infinity'), 'discount_pct'),
    (5, None, 'services_total'),
    (5, D(-1), 'services_total'),
    (5, D('NaN'), 'services_total'),
    (5, D('Infinity'), 'services_total'),
])
def test_price_rejects_invalid_arguments(position, value, expected_name):
    arguments = [D(60), 1, 'minute', D(10), D(0), D(0)]
    arguments[position] = value
    with pytest.raises(ValueError, match=expected_name):
        calculate_price(*arguments)


def test_operation_commit_rollback_and_local_actor(orm_database):
    factory, settings = orm_database
    engine = factory.kw['bind']
    with operation(factory, 1) as session:
        assert session.scalar(text('SHOW transaction_isolation')) == 'read committed'
        connection_id = session.scalar(text('SELECT pg_backend_pid()'))
        session.add(Service(name='committed by ORM', price=D('1.23')))
        car = session.scalars(select(Vehicle).order_by(Vehicle.id)).first()
        vehicle_id = car.id
        before_km = car.kilometrage
        car.kilometrage += 1
    with engine.connect() as observer:
        assert observer.scalar(text('SELECT pg_backend_pid()')) == connection_id
        assert observer.scalar(text("SELECT nullif(current_setting('app.actor_id',true),'')")) is None
        assert observer.scalar(select(Service.price).where(Service.name == 'committed by ORM')) == D('1.23')
        audit = sql.SQL('SELECT actor_id FROM {}.audit_log WHERE entity=\'vehicles\' AND entity_id=%s ORDER BY id DESC LIMIT 1').format(sql.Identifier(settings.schema))
        with psycopg.connect(**settings.connection_kwargs()) as conn:
            assert conn.execute(audit, (vehicle_id,)).fetchone() == (1,)
    with pytest.raises(IntegrityError):
        with operation(factory, 2) as session:
            car = session.get(Vehicle, vehicle_id)
            car.kilometrage += 1
            session.flush()  # Includes an audit row, which must also roll back.
            session.add(Service(name='committed by ORM', price=D('2.34')))
            # Unique violation happens in the exit/commit flush, not in the body.
    with operation(factory, 2) as session:
        assert session.get(Vehicle, vehicle_id).kilometrage == before_km + 1
        assert session.scalar(text("SELECT current_setting('app.actor_id')")) == '2'
    with psycopg.connect(**settings.connection_kwargs()) as conn:
        assert conn.execute(audit, (vehicle_id,)).fetchone() == (1,)
    with pytest.raises(RuntimeError, match='application failure'):
        with operation(factory, 1) as session:
            session.add(Service(name='rolled back', price=D('1')))
            session.flush()
            raise RuntimeError('application failure')
    with engine.connect() as observer:
        assert observer.scalar(select(Service.id).where(Service.name == 'rolled back')) is None
        assert observer.scalar(text("SELECT nullif(current_setting('app.actor_id',true),'')")) is None
