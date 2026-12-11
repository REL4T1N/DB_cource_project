"""Atomic, bounded CSV import through mapped tables and shared vehicle rules."""
import argparse
import csv
from itertools import islice
from pathlib import Path
import re
import sys

# Also support the established `python scripts/import_vehicles.py FILE` command.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import (BigInteger, DateTime, Integer, SmallInteger, Text, cast,
                        column, extract, insert, select, values)
from sqlalchemy.exc import DBAPIError

from app.errors import ApiError
from app.orm import Maintenance, Vehicle
from app.vehicle_rules import (automatic_maintenance_values,
                               normalized_vehicle_expression, vehicle_record)
from scripts.orm_db import operator_session

HEADER = ["model_id","plate","vin","manufacture_year","fuel_type","fuel_level","kilometrage","commissioned_at"]
BATCH_SIZE = 500
MAX_BATCH_SIZE = 5000  # Nine bound VALUES columns must fit PostgreSQL's parameter limit.
IMPORT_LOCK = 7812510601


class CSVImportError(RuntimeError):
    def __init__(self, number, reason):
        self.record = number
        super().__init__(f'CSV record {number} (header is record 1): {reason}')


def records(reader):
    number = 2
    while True:
        try:
            row = next(reader, None)
        except csv.Error:
            raise ValueError(f'CSV record {number}: invalid CSV syntax') from None
        if row is None:
            return
        if len(row) != len(HEADER) or any('\n' in item or '\r' in item for item in row):
            raise ValueError(f'CSV record {number}: expected eight single-line fields')
        if not row[-1].endswith('Z') and not re.search(r'[+-]\d{2}:\d{2}$', row[-1]):
            raise ValueError(f'CSV record {number}: commissioned_at requires a UTC offset')
        yield (number, *row)
        number += 1


def normalized_records(session, batch):
    source = values(column('record', BigInteger), *(column(name, Text) for name in HEADER),
                    name='csv_input').data(batch)
    entered = cast(source.c.commissioned_at, DateTime(timezone=True))
    statement = select(source.c.record, cast(source.c.model_id, BigInteger).label('model_id'),
        normalized_vehicle_expression('license_plate_number', source.c.plate).label('license_plate_number'),
        normalized_vehicle_expression('vin', source.c.vin).label('vin'),
        cast(source.c.manufacture_year, Integer).label('manufacture_year'),
        normalized_vehicle_expression('fuel_type', source.c.fuel_type).label('fuel_type'),
        cast(source.c.fuel_level, SmallInteger).label('fuel_level'),
        cast(source.c.kilometrage, Integer).label('kilometrage'),
        # Keep timestamp text for INSERT binding: PostgreSQL retains DateStyle and
        # support for years outside Python datetime's range.
        source.c.commissioned_at, extract('year', entered).label('commissioned_year'))\
        .order_by(source.c.record)
    result = []
    for row in session.execute(statement).mappings():
        fields = dict(row)
        number, year = fields.pop('record'), fields.pop('commissioned_year')
        result.append((number, vehicle_record(fields, year)))
    return result


def write_batch(session, batch):
    prepared = normalized_records(session, batch)
    inserted = session.execute(insert(Vehicle).returning(Vehicle.id, Vehicle.vin),
                               [fields for _, fields in prepared]).all()
    # Never assume RETURNING follows input order. VIN is normalized and unique.
    by_vin = {vin: vehicle_id for vehicle_id, vin in inserted}
    jobs = [job for _, row in prepared if (job := automatic_maintenance_values(
        by_vin[row['vin']], row['fuel_level'], row['commissioned_at'])) is not None]
    if jobs:
        # RETURNING enables SQLAlchemy's multi-VALUES insertmanyvalues path here
        # too; no per-job round trip or dependency on the returned ID order.
        session.execute(insert(Maintenance).returning(Maintenance.id), jobs).close()


def rejection(error):
    if isinstance(error, ApiError):
        return error.code
    state = getattr(error.orig, 'sqlstate', None)
    constraint = getattr(getattr(error.orig, 'diag', None), 'constraint_name', None)
    if state == '23505' and constraint in {'vehicles_vin_key', 'vehicles_license_plate_number_key'}:
        return 'duplicate ' + ('vin' if constraint == 'vehicles_vin_key' else 'plate')
    if state == '23503' and constraint == 'vehicles_model_id_fkey':
        return 'unknown model_id'
    # Do not print SQL, parameters, connection strings or arbitrary trigger text.
    return f'database rejected the record (SQLSTATE {state or "unknown"})'


def checked_batch(session, batch):
    try:
        with session.begin_nested():
            write_batch(session, batch)
        return
    except (DBAPIError, ApiError) as error:
        original = error
    # Only failed batches take this path. Successful prefixes intentionally remain
    # visible inside the probe, so duplicates within the batch report the later row.
    # The entire probe rolls back, including every SQL audit row and automatic job.
    probe = session.begin_nested()
    try:
        for row in batch:
            try:
                write_batch(session, [row])
            except (DBAPIError, ApiError) as error:
                raise CSVImportError(row[0], rejection(error)) from None
        # A statement-level/non-repeatable technical failure has no proven source
        # record. Report its batch honestly and abort the entire file anyway.
        raise RuntimeError(f'CSV records {batch[0][0]}-{batch[-1][0]}: batch failed; '
                           f'could not isolate a record ({rejection(original)})') from None
    finally:
        probe.rollback()


def import_csv(path, *, batch_size=BATCH_SIZE):
    if type(batch_size) is not int or not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise ValueError(f'batch_size must be an integer from 1 to {MAX_BATCH_SIZE}')
    with Path(path).open(encoding='utf-8-sig', newline='') as source:
        reader = csv.reader(source, strict=True)
        try:
            header = next(reader, None)
        except csv.Error:
            raise ValueError('Unexpected CSV header') from None
        if header != HEADER:
            raise ValueError('Unexpected header; expected ' + ','.join(HEADER))
        rows = records(reader)
        try:
            with operator_session(lock_key=IMPORT_LOCK) as session:
                while batch := list(islice(rows, batch_size)):
                    checked_batch(session, batch)
        except DBAPIError as error:
            # Includes failed COMMIT. The operator boundary has already rolled back.
            raise RuntimeError('Import transaction failed; no records committed '
                               f'({rejection(error)})') from None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('file')
    parser.add_argument('--batch-size', type=int, default=BATCH_SIZE)
    args = parser.parse_args()
    try:
        import_csv(args.file, batch_size=args.batch_size)
    except (ValueError, RuntimeError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print('Import committed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
