"""Offer services; prices are locked by the existing rental-start service."""
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import flag_modified

from app.catalog import locked
from app.errors import ApiError
from app.fleet_queries import page, values
from app.orm import Maintenance, Rental, Service, Tariff, User, Vehicle
from app.transactions import run_operation
from app.verifications import admin


def resource(collection):
    if collection not in {'tariffs', 'services'}:
        raise ApiError(422, 'INVALID_RESOURCE')
    return Tariff if collection == 'tariffs' else Service


def save(session, actor_id, collection, entry_id, changes):
    admin(session, actor_id)
    model = resource(collection)
    changes = dict(changes)
    if 'name' in changes:
        changes['name'] = session.scalar(select(func.btrim(changes['name'])))
        if not changes['name']:
            raise ApiError(422, 'INVALID_RESOURCE')
    if entry_id is None:
        row = model(**changes)
        session.add(row)
    else:
        row = locked(session, actor_id, model, entry_id)
        for field, value in changes.items():
            setattr(row, field, value)
            flag_modified(row, field)
    session.flush()
    return values(row)


def card(session, actor_id, collection, entry_id, remove):
    admin(session, actor_id)
    row = locked(session, actor_id, resource(collection), entry_id)
    result = values(row)
    if remove:
        session.delete(row)
        session.flush()
    return result


def listing(session, actor_id, collection, query):
    admin(session, actor_id)
    return page(session, filtered_offers(resource(collection), query), query)


def filtered_offers(model, query):
    statement = select(model)
    if query.name is not None:
        statement = statement.where(func.strpos(func.lower(model.name), func.lower(query.name)) > 0)
    if query.enabled is not None:
        statement = statement.where(model.enabled == query.enabled)
    return statement


def available_services(session, query):
    # Public catalog always excludes disabled services, including enabled=false.
    return page(session, filtered_offers(Service, query).where(Service.enabled), query,
                reverse_tie=True)


def available_tariffs(session, actor_id, vehicle_id, query):
    if session.scalar(select(User.id).where(User.id == actor_id)) is None:
        raise ApiError(403, 'FORBIDDEN')
    if session.scalar(select(Vehicle.id).where(Vehicle.id == vehicle_id)) is None:
        raise ApiError(404, 'NOT_FOUND', field='vehicle_id')
    available = select(Vehicle.id).where(Vehicle.id == vehicle_id,
        Vehicle.status == 'available', Vehicle.fuel_level >= 15,
        ~select(Maintenance.id).where(Maintenance.vehicle_id == Vehicle.id,
                                     Maintenance.closed_at.is_(None)).exists(),
        ~select(Rental.id).where(Rental.vehicle_id == Vehicle.id, Rental.status == 'active').exists()).exists()
    return page(session, select(Tariff).where(Tariff.enabled, available), query)


class Offers:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    def _run(self, actor_id, service, *args):
        try:
            return run_operation(self.session_factory, actor_id, 'offers', service, *args)
        except IntegrityError as error:
            state, constraint = error.orig.sqlstate, error.orig.diag.constraint_name
            if state == '23505' and constraint in {'tariffs_name_key', 'services_name_key'}:
                raise ApiError(409, 'RESOURCE_EXISTS') from None
            if (state == '23503' and service == card and args[-1]
                    and constraint in {'rentals_tariff_id_fkey', 'rental_services_service_id_fkey'}):
                raise ApiError(409, 'RESOURCE_IN_USE') from None
            raise

    def save(self, actor_id, collection, body, entry_id=None):
        return self._run(actor_id, save, collection, entry_id, body.model_dump(exclude_unset=True))

    def card(self, actor_id, collection, entry_id, *, remove=False):
        return self._run(actor_id, card, collection, entry_id, remove)

    def page(self, actor_id, collection, query):
        return self._run(actor_id, listing, collection, query)
