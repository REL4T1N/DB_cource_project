"""Administrative maintenance reads without legacy functions or read views."""
from sqlalchemy import case, select

from app.errors import ApiError
from app.fleet_queries import page
from app.orm import Maintenance, Vehicle
from app.verifications import admin


def details():
    return select(Maintenance.id, Maintenance.vehicle_id, Maintenance.source_rental_id,
        Maintenance.origin, Maintenance.reason, Maintenance.opened_by, Maintenance.closed_by,
        Maintenance.opened_at, Maintenance.closed_at, Maintenance.close_km, Maintenance.close_fuel,
        case((Maintenance.closed_at.is_(None), 'open'), else_='closed').label('state'),
        Vehicle.license_plate_number, Vehicle.status.label('vehicle_status'),
        Vehicle.kilometrage, Vehicle.fuel_level).join(Vehicle, Vehicle.id == Maintenance.vehicle_id)


def listing(session, actor_id, query):
    admin(session, actor_id)
    statement = details()
    if query.state is not None:
        statement = statement.where(Maintenance.closed_at.is_(None) if query.state == 'open'
                                    else Maintenance.closed_at.is_not(None))
    for field in ('vehicle_id', 'origin'):
        value = getattr(query, field)
        if value is not None:
            statement = statement.where(getattr(Maintenance, field) == value)
    return page(session, statement, query, reverse_tie=True)


def card(session, actor_id, maintenance_id):
    admin(session, actor_id)
    row = session.execute(details().where(Maintenance.id == maintenance_id)).mappings().one_or_none()
    if row is None:
        raise ApiError(404, 'NOT_FOUND', field='maintenance_id')
    return dict(row)
