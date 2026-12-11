"""Fleet CRUD commits the vehicle, automatic maintenance and SQL audit together."""
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import flag_modified

from app.errors import ApiError
from app.fleet_queries import page, values
from app.orm import Maintenance, Model, Rental, Vehicle
from app.transactions import run_operation
from app.vehicle_rules import (automatic_maintenance_values, commissioning_year,
                               normalize_vehicle_fields, prepare_vehicle_values)
from app.verifications import admin


def locked(session, actor_id, vehicle_id):
    row = session.scalars(select(Vehicle).where(Vehicle.id == vehicle_id).with_for_update()
                          .execution_options(populate_existing=True)).first()
    if row is None:
        raise ApiError(404, 'NOT_FOUND', field='vehicle_id')
    admin(session, actor_id)
    return row


def create(session, actor_id, body):
    admin(session, actor_id)
    car = Vehicle(**prepare_vehicle_values(session, body.model_dump()))
    session.add(car)
    session.flush()
    maintenance = automatic_maintenance_values(car.id, car.fuel_level, car.commissioned_at)
    if maintenance is not None:
        session.add(Maintenance(**maintenance))
        session.flush()
    return values(car)


def patch(session, actor_id, vehicle_id, body):
    admin(session, actor_id)
    changes = normalize_vehicle_fields(session, body.model_dump(exclude_none=True))
    if (not changes or vehicle_id <= 0 or changes.get('model_id', 1) <= 0
            or not 1886 <= changes.get('manufacture_year', 1886) <= 32767):
        raise ApiError(422, 'INVALID_RESOURCE')
    car = locked(session, actor_id, vehicle_id)
    if ('manufacture_year' in changes
            and changes['manufacture_year'] > commissioning_year(session, car.commissioned_at)):
        raise ApiError(422, 'INVALID_RESOURCE', field='manufacture_year')
    if changes.get('model_id', car.model_id) != car.model_id:
        if session.scalar(select(select(Rental.id).where(Rental.vehicle_id == car.id).exists())):
            raise ApiError(409, 'HISTORY_CONFLICT', field='model_id')
    for key, value in changes.items():
        setattr(car, key, value)
        # The existing SQL audit records UPDATE even if values are identical.
        flag_modified(car, key)
    session.flush()
    return values(car)


def remove(session, actor_id, vehicle_id):
    admin(session, actor_id)
    session.delete(locked(session, actor_id, vehicle_id))
    session.flush()


def card(session, actor_id, vehicle_id):
    admin(session, actor_id)
    car = session.get(Vehicle, vehicle_id)
    if car is None:
        raise ApiError(404, 'NOT_FOUND', field='vehicle_id')
    return values(car)


def listing(session, actor_id, query):
    admin(session, actor_id)
    statement = select(Vehicle).join(Model, Model.id == Vehicle.model_id)
    for column, value in ((Model.brand_id, query.brand_id), (Vehicle.model_id, query.model_id),
                          (Vehicle.status, query.status), (Vehicle.fuel_type, query.fuel_type)):
        if value is not None:
            statement = statement.where(column == value)
    return page(session, statement, query)


class Vehicles:
    def __init__(self, settings, session_factory):
        self.settings = settings
        self.session_factory = session_factory

    def _run(self, actor_id, service, *args):
        try:
            return run_operation(self.session_factory, actor_id, 'fleet', service, *args)
        except IntegrityError as error:
            state, constraint = error.orig.sqlstate, error.orig.diag.constraint_name
            unique = {'vehicles_vin_key': 'vin', 'vehicles_license_plate_number_key': 'license_plate_number'}
            if state == '23505' and constraint in unique:
                raise ApiError(409, 'RESOURCE_EXISTS', field=unique[constraint]) from None
            if state == '23503':
                if service in {create, patch} and constraint == 'vehicles_model_id_fkey':
                    raise ApiError(422, 'INVALID_REFERENCE', field='model_id') from None
                if service == remove and constraint in {'rentals_vehicle_id_fkey', 'maintenance_vehicle_id_fkey'}:
                    raise ApiError(409, 'RESOURCE_IN_USE') from None
            raise

    def create(self, actor_id, body):
        return self._run(actor_id, create, body)

    def patch(self, actor_id, vehicle_id, body):
        return self._run(actor_id, patch, vehicle_id, body)

    def delete(self, actor_id, vehicle_id):
        self._run(actor_id, remove, vehicle_id)

    def card(self, actor_id, vehicle_id):
        return self._run(actor_id, card, vehicle_id)

    def page(self, actor_id, query):
        return self._run(actor_id, listing, query)
