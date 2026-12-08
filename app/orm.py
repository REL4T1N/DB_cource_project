"""Mappings of existing SQL-owned tables. This metadata is never used for DDL.

SCHEMA is translated by the engine to Settings.schema. Domain columns use their
underlying Python-compatible SQL types; domain checks remain owned by PostgreSQL.
"""
from sqlalchemy import (
    BigInteger, Boolean, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint,
    Identity, Integer, MetaData, Numeric, SmallInteger, Table, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase

SCHEMA = 'application'


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


def identity():
    return Column(BigInteger, Identity(always=True), primary_key=True)


def reference(target, **kwargs):
    return Column(BigInteger, ForeignKey(f'{SCHEMA}.{target}',
                  ondelete='RESTRICT', onupdate='RESTRICT'), **kwargs)


def composite(local, remote):
    return ForeignKeyConstraint(local, [f'{SCHEMA}.{c}' for c in remote],
                                ondelete='RESTRICT', onupdate='RESTRICT')


# FK target only, no ORM class: brands are outside participant 2 operations.
Table('brands', Base.metadata, Column('id', BigInteger, primary_key=True),
      Column('name', Text, nullable=False))


class User(Base):
    __tablename__ = 'users'
    id = identity()
    full_name = Column(Text, nullable=False)
    phone = Column(Text, nullable=False, unique=True)
    email = Column(Text, nullable=False, unique=True)
    birth_date = Column(Date, nullable=False)
    password_hash = Column(Text, nullable=False)
    role = Column(Text, nullable=False, server_default=text("'client'"))
    verification_status = Column(Text, nullable=True, server_default=text("'pending'"))
    review_version = Column(Integer, nullable=False, server_default=text('0'))
    review_submitted_at = Column(DateTime(timezone=True), nullable=True)
    decision_by = reference('users.id', nullable=True)
    decision_at = Column(DateTime(timezone=True), nullable=True)
    decision_reason = Column(Text, nullable=True)
    rating = Column(Numeric(2, 1), nullable=True)


class DrivingLicense(Base):
    __tablename__ = 'driving_licenses'
    id = identity()
    user_id = reference('users.id', nullable=False, unique=True)
    driving_license_id = Column(Text, nullable=False, unique=True)
    issue_date = Column(Date, nullable=False)
    expiration_date = Column(Date, nullable=False)


class LicenseCategory(Base):
    __tablename__ = 'license_categories'
    license_id = Column(BigInteger, ForeignKey(f'{SCHEMA}.driving_licenses.id',
                        ondelete='CASCADE', onupdate='RESTRICT'), primary_key=True)
    category = Column(Text, primary_key=True)


class Model(Base):
    __tablename__ = 'models'
    id = identity()
    brand_id = reference('brands.id', nullable=False)
    name = Column(Text, nullable=False)
    category = Column(Text, nullable=False)


class Vehicle(Base):
    __tablename__ = 'vehicles'
    id = identity()
    model_id = reference('models.id', nullable=False)
    license_plate_number = Column(Text, nullable=False, unique=True)
    vin = Column(Text, nullable=False, unique=True)
    manufacture_year = Column(SmallInteger, nullable=False)
    fuel_type = Column(Text, nullable=False)
    fuel_level = Column(SmallInteger, nullable=False)
    kilometrage = Column(Integer, nullable=False)
    status = Column(Text, nullable=False)
    commissioned_at = Column(DateTime(timezone=True), nullable=False)


class Tariff(Base):
    __tablename__ = 'tariffs'
    id = identity()
    name = Column(Text, nullable=False, unique=True)
    billing_mode = Column(Text, nullable=False)
    unit_rate = Column(Numeric(14, 2), nullable=False)
    enabled = Column(Boolean, nullable=False, server_default=text('true'))


class Service(Base):
    __tablename__ = 'services'
    id = identity()
    name = Column(Text, nullable=False, unique=True)
    price = Column(Numeric(14, 2), nullable=False)
    enabled = Column(Boolean, nullable=False, server_default=text('true'))


class Rental(Base):
    __tablename__ = 'rentals'
    __table_args__ = (UniqueConstraint('user_id', 'start_key'),
                      UniqueConstraint('user_id', 'finish_key'),
                      UniqueConstraint('id', 'user_id'), UniqueConstraint('id', 'vehicle_id'))
    id = identity()
    user_id = reference('users.id', nullable=False)
    vehicle_id = reference('vehicles.id', nullable=False)
    tariff_id = reference('tariffs.id', nullable=False)
    start_time = Column(DateTime(timezone=True), nullable=False)
    end_time = Column(DateTime(timezone=True), nullable=True)
    status = Column(Text, nullable=False)
    start_km = Column(Integer, nullable=False)
    end_km = Column(Integer, nullable=True)
    distance_km = Column(Integer, nullable=True)
    start_fuel = Column(SmallInteger, nullable=False)
    end_fuel = Column(SmallInteger, nullable=True)
    billing_mode = Column(Text, nullable=False)
    unit_rate = Column(Numeric(14, 2), nullable=False)
    discount_pct = Column(Numeric(5, 2), nullable=False, server_default=text('0'))
    price = Column(Numeric(14, 2), nullable=True)
    start_key = Column(UUID(as_uuid=True), nullable=False)
    finish_key = Column(UUID(as_uuid=True), nullable=True)
    start_payload = Column(JSONB, nullable=False)
    finish_payload = Column(JSONB(none_as_null=True), nullable=True)


class RentalService(Base):
    __tablename__ = 'rental_services'
    rental_id = reference('rentals.id', primary_key=True)
    service_id = reference('services.id', primary_key=True)
    unit_price = Column(Numeric(14, 2), nullable=False)


class Payment(Base):
    __tablename__ = 'payments'
    __table_args__ = (UniqueConstraint('rental_id', 'request_key'),)
    id = identity()
    rental_id = reference('rentals.id', nullable=False)
    amount = Column(Numeric(14, 2), nullable=False)
    status = Column(Text, nullable=False)
    attempted_at = Column(DateTime(timezone=True), nullable=False)
    request_key = Column(UUID(as_uuid=True), nullable=False)


class PaymentSimulatorConfig(Base):
    __tablename__ = 'payment_simulator_config'
    singleton = Column(Boolean, primary_key=True, server_default=text('true'))
    decline = Column(Boolean, nullable=False, server_default=text('false'))


class Promocode(Base):
    __tablename__ = 'promocodes'
    id = identity()
    code = Column(Text, nullable=False, unique=True)
    percent = Column(Numeric(5, 2), nullable=False)
    valid_from = Column(DateTime(timezone=True), nullable=False)
    valid_until = Column(DateTime(timezone=True), nullable=False)
    enabled = Column(Boolean, nullable=False, server_default=text('true'))


class UserPromocode(Base):
    __tablename__ = 'user_promocodes'
    __table_args__ = (composite(['rental_id', 'user_id'], ['rentals.id', 'rentals.user_id']),)
    user_id = reference('users.id', primary_key=True)
    promocode_id = reference('promocodes.id', primary_key=True)
    assigned_at = Column(DateTime(timezone=True), nullable=False)
    rental_id = Column(BigInteger, nullable=True, unique=True)
    used_at = Column(DateTime(timezone=True), nullable=True)


class Maintenance(Base):
    __tablename__ = 'maintenance'
    __table_args__ = (
        composite(['source_rental_id', 'vehicle_id'], ['rentals.id', 'rentals.vehicle_id']),
        UniqueConstraint('opened_by', 'open_key'), UniqueConstraint('closed_by', 'close_key'),
    )
    id = identity()
    vehicle_id = reference('vehicles.id', nullable=False)
    opened_by = reference('users.id', nullable=True)
    closed_by = reference('users.id', nullable=True)
    source_rental_id = Column(BigInteger, nullable=True, unique=True)
    origin = Column(Text, nullable=False)
    reason = Column(Text, nullable=False)
    opened_at = Column(DateTime(timezone=True), nullable=False)
    closed_at = Column(DateTime(timezone=True), nullable=True)
    open_key = Column(UUID(as_uuid=True), nullable=True)
    close_key = Column(UUID(as_uuid=True), nullable=True)
    close_km = Column(Integer, nullable=True)
    close_fuel = Column(SmallInteger, nullable=True)
