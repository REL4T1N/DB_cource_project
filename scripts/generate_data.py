"""Versioned Python simulation and atomic SQLAlchemy demo/load generation."""
import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import literal, select, text, union_all
from sqlalchemy.exc import DBAPIError

from app.orm import (SCHEMA, Brand, DrivingLicense, LicenseCategory, Maintenance,
    Model, Payment, Promocode, Rental, RentalService, Service, Tariff, User, UserPromocode, Vehicle)
from app.vehicle_rules import automatic_maintenance_values, vehicle_record
from scripts.fixture_simulation import GENERATOR_VERSION, MOSCOW, simulate
from scripts.fixture_storage import HistoryWriter, insert_rows, update_rows
from scripts.orm_db import operator_session

BATCH_SIZE = 500
EMPTY_MODELS = (User, Brand, Model, Vehicle, Tariff, Service, Promocode, DrivingLicense,
                LicenseCategory, Rental, RentalService, Payment, UserPromocode, Maintenance)

# Хеш для демонстрационных учётных записей. Пароль для входа в набор данных не включён.
FIXTURE_HASH = '$argon2id$v=19$m=65536,t=3,p=4$kQiE+hrSzPloM9JRRB+4dQ$bkGQH1CIlc0K+GJaPRL994B6lIzGkpJK6uTxqphigp0'


def moment(year, month=1, day=1):
    return datetime(year, month, day, tzinfo=MOSCOW)


def catalogs(session):
    admin = insert_rows(session, User, [dict(full_name='Администратор демонстрации',
        phone='+79990000000', email='admin@fixture.test', birth_date=date(1990, 1, 1),
        password_hash=FIXTURE_HASH, role='admin', verification_status=None)], User.id)[0][0]
    clients = []
    for i in range(1, 102):
        pending = i == 101
        clients.append(dict(full_name=f'Клиент {i}', phone=f'+7999{i:07d}', email=f'client{i}@fixture.test',
            birth_date=date(1985, 1, 1) + timedelta(days=i), password_hash=FIXTURE_HASH,
            verification_status='pending' if pending else 'blocked' if i == 100 else 'verified',
            review_version=0 if pending else 2, review_submitted_at=None if pending else moment(2023, 1, 4),
            decision_at=None if pending else moment(2023, 1, 5), decision_by=None if pending else admin,
            decision_reason='Учебная блокировка' if i == 100 else None))
    client_ids = {email: pk for pk, email in insert_rows(session, User, clients, User.id, User.email)}
    documents = [dict(user_id=client_ids[f'client{i}@fixture.test'],
        driving_license_id=f'DL-{client_ids[f"client{i}@fixture.test"]}', issue_date=date(2020, 1, 1),
        expiration_date=date(2025, 1, 31) if i == 99 else date(2035, 1, 1)) for i in range(1, 101)]
    licenses = insert_rows(session, DrivingLicense, documents, DrivingLicense.id)
    insert_rows(session, LicenseCategory, [dict(license_id=pk, category='B') for pk, in licenses])
    brands = dict((name, pk) for pk, name in insert_rows(session, Brand,
        [dict(name=name) for name in ('Lada', 'Kia', 'Renault')], Brand.id, Brand.name))
    models = sorted(pk for pk, in insert_rows(session, Model,
        [dict(brand_id=brands[brand], name=name, category='B')
         for brand, name in (('Lada', 'Vesta'), ('Kia', 'Rio'), ('Renault', 'Logan'))], Model.id))
    tariffs = {mode: dict(id=pk, billing_mode=mode, unit_rate=rate) for pk, mode, rate in insert_rows(session,
        Tariff, [dict(name='Минута', billing_mode='minute', unit_rate=Decimal(10)),
                 dict(name='Километр', billing_mode='km', unit_rate=Decimal(4))],
        Tariff.id, Tariff.billing_mode, Tariff.unit_rate)}
    services = {name: dict(id=pk, name=name, price=price) for pk, name, price in insert_rows(session, Service,
        [dict(name=name, price=Decimal(price)) for name, price in
         (('Детское кресло', 80), ('Дополнительное оборудование', 50), ('Бустер', 50))],
        Service.id, Service.name, Service.price)}
    promos = {code: dict(id=pk, code=code, percent=percent) for pk, code, percent in insert_rows(session, Promocode,
        [dict(code=code, percent=Decimal(percent), valid_from=moment(2024), valid_until=moment(2034))
         for code, percent in (('FIRST10', 10), ('FREE100', 100))], Promocode.id, Promocode.code, Promocode.percent)}
    cars = [vehicle_record(dict(model_id=models[(i-1) % 3], license_plate_number=f'DEMO{i}',
        vin=f'{i:017d}', manufacture_year=2022, fuel_type='petrol', fuel_level=70,
        kilometrage=0, commissioned_at=moment(2024)), 2024) for i in range(1, 33)]
    ids = {vin: pk for pk, vin in insert_rows(session, Vehicle, cars, Vehicle.id, Vehicle.vin)}
    cars = [dict(id=ids[car['vin']], **car) for car in cars]
    drivers = [client_ids[email] for email in sorted(f'client{i}@fixture.test' for i in range(1, 99))]
    return admin, models, drivers, cars, tariffs, services, promos


def generate(count, seed, profile='demo', *, batch_size=BATCH_SIZE):
    if type(count) is not int or count < 1000 or type(seed) is not int or not 0 <= seed <= 2**31-1:
        raise ValueError("count >= 1000; seed must be a non-negative int32")
    if profile not in ("demo", "load"):
        raise ValueError("unrecognized profile")
    if profile == "load" and count < 100000:
        raise ValueError("load requires at least 100000 completed trips")
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError('batch_size must be an integer from 1 to 1000')
    with operator_session(lock_key=7812510601) as session:
        occupied = session.scalar(union_all(*(select(literal(model.__tablename__)).where(
            select(next(iter(model.__table__.primary_key))).exists()) for model in EMPTY_MODELS)).limit(1))
        if occupied:
            raise RuntimeError(f'Fixture requires an empty database: {occupied}')
        admin, models, drivers, cars, tariffs, services, promos = catalogs(session)
        writer = HistoryWriter(session, batch_size)
        result = simulate(cars, drivers, tariffs, services, promos, admin, count, seed, writer)
        writer.active(result['active'])
        # Exactly one final UPDATE per initial car, even for an unchanged value.
        update_rows(session, Vehicle, result['cars'], ('kilometrage', 'fuel_level', 'status'))
        shop = vehicle_record(dict(model_id=min(models), license_plate_number='SHOP01', vin='TEST0000000000001',
            manufacture_year=2022, fuel_type='petrol', fuel_level=14, kilometrage=1000,
            commissioned_at=result['last_time']), result['last_time'].year)
        shop_id = insert_rows(session, Vehicle, [shop], Vehicle.id)[0][0]
        insert_rows(session, Maintenance, [automatic_maintenance_values(shop_id, 14, result['last_time'])])
        schema = session.connection().get_execution_options()['schema_translate_map'][SCHEMA]
        quoted = session.bind.dialect.identifier_preparer.quote_schema(schema)
        session.execute(text(f'REFRESH MATERIALIZED VIEW {quoted}.mv_monthly_revenue'))
        stats = dict(version=GENERATOR_VERSION, seed=seed, profile=profile, batch_size=batch_size,
            completed=count, active=len(result['active']), vehicles=33, users=102, **writer.counts)
        stats['maintenance'] += 1
    return stats


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["demo", "load"], default="demo")
    parser.add_argument("--count", type=int)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument('--batch-size', type=int, default=BATCH_SIZE)
    parser.add_argument('--version', action='version', version=GENERATOR_VERSION)
    args = parser.parse_args()
    size = args.count if args.count is not None else (100000 if args.profile == "load" else 1000)
    if args.profile == "load" and size < 100000:
        parser.error("load requires at least 100000 trips")
    try:
        generate(size, args.seed, args.profile, batch_size=args.batch_size)
    except (ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except DBAPIError:
        print('Generation transaction failed; no data committed.', file=sys.stderr)
        return 1
    print(f"Generated {size} completed trips and their payments.")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
