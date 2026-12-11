"""Vehicle preparation rules shared by live creation and batch imports."""
import re

from sqlalchemy import extract, func, select
from app.errors import ApiError


def vehicle_status(fuel_level):
    if type(fuel_level) is not int or not 0 <= fuel_level <= 100:
        raise ApiError(422, 'INVALID_RESOURCE')
    return 'maintenance' if fuel_level < 15 else 'available'


def automatic_maintenance_values(vehicle_id, fuel_level, commissioned_at):
    if vehicle_status(fuel_level) == 'available':
        return None
    return dict(vehicle_id=vehicle_id, origin='auto_low_fuel', reason='low_fuel',
                opened_at=commissioned_at)


def normalize_vehicle_fields(session, fields):
    fields = dict(fields)
    names = [name for name in ('license_plate_number', 'vin', 'fuel_type') if name in fields]
    if names:
        expressions = [normalized_vehicle_expression(name, fields[name]) for name in names]
        fields.update(zip(names, session.execute(select(*expressions)).one()))
    validate_normalized_fields(fields)
    return fields


def normalized_vehicle_expression(name, value):
    return func.btrim(value) if name == 'fuel_type' else func.upper(func.btrim(value))


def validate_normalized_fields(fields):
    if (any(not fields[name] for name in ('license_plate_number', 'vin', 'fuel_type') if name in fields)
            or ('vin' in fields and not re.fullmatch('[A-HJ-NPR-Z0-9]{17}', fields['vin']))):
        raise ApiError(422, 'INVALID_RESOURCE')


def commissioning_year(session, commissioned_at):
    return session.scalar(select(extract('year', func.timezone('Europe/Moscow', commissioned_at))))


def vehicle_record(fields, commissioned_year):
    """Prepare one normalized record without I/O, usable by batch writers."""
    validate_normalized_fields(fields)
    if (fields['manufacture_year'] < 1886 or fields['manufacture_year'] > 32767
            or fields['manufacture_year'] > commissioned_year
            or fields['model_id'] <= 0 or fields['kilometrage'] < 0):
        raise ApiError(422, 'INVALID_RESOURCE')
    return {**fields, 'status': vehicle_status(fields['fuel_level'])}


def prepare_vehicle_values(session, fields):
    fields = normalize_vehicle_fields(session, fields)
    return vehicle_record(fields, commissioning_year(session, fields['commissioned_at']))
