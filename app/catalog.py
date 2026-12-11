"""Administrative brand/model services with SQL normalization and row locks."""
import re

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import flag_modified

from app.errors import ApiError
from app.fleet_queries import page, values
from app.orm import Brand, Model, Rental, Vehicle
from app.transactions import run_operation
from app.verifications import admin


def resource(collection):
    if collection not in {'brands', 'models'}:
        raise ApiError(422, 'INVALID_RESOURCE')
    return Brand if collection == 'brands' else Model


def locked(session, actor_id, model, entry_id):
    row = session.scalars(select(model).where(model.id == entry_id).with_for_update()
                          .execution_options(populate_existing=True)).first()
    if row is None:
        raise ApiError(404, 'NOT_FOUND')
    admin(session, actor_id)
    return row


def save_brand(session, actor_id, body, entry_id):
    admin(session, actor_id)
    name = session.scalar(select(func.btrim(body.name)))
    if not name or (entry_id is not None and entry_id <= 0):
        raise ApiError(422, 'INVALID_RESOURCE')
    if entry_id is None:
        row = Brand(name=name)
        session.add(row)
    else:
        row = locked(session, actor_id, Brand, entry_id)
        # Preserve the old UPDATE even when the name is unchanged.
        row.name = name
        flag_modified(row, 'name')
    session.flush()
    return values(row)


def save_model(session, actor_id, body, entry_id):
    admin(session, actor_id)
    changes = body.model_dump(exclude_none=True)
    if 'name' in changes:
        changes['name'] = session.scalar(select(func.btrim(changes['name'])))
    if (not changes or (entry_id is not None and entry_id <= 0)
            or ('name' in changes and not changes['name'])
            or ('brand_id' in changes and changes['brand_id'] <= 0)
            or ('category' in changes and not re.fullmatch('[A-Z][A-Z0-9]*', changes['category']))
            or (entry_id is None and set(changes) != {'brand_id', 'name', 'category'})):
        raise ApiError(422, 'INVALID_RESOURCE')
    if entry_id is None:
        row = Model(**changes)
        session.add(row)
    else:
        row = locked(session, actor_id, Model, entry_id)
        if (changes.get('brand_id', row.brand_id) != row.brand_id
                or changes.get('category', row.category) != row.category):
            # Never acquire a vehicle lock after this model lock.
            history = select(Rental.id).join(Vehicle, Vehicle.id == Rental.vehicle_id)\
                .where(Vehicle.model_id == entry_id).exists()
            if session.scalar(select(history)):
                raise ApiError(409, 'HISTORY_CONFLICT')
        for key, value in changes.items():
            setattr(row, key, value)
            flag_modified(row, key)
    session.flush()
    return values(row)


def get_card(session, actor_id, collection, entry_id):
    admin(session, actor_id)
    row = session.get(resource(collection), entry_id)
    if row is None:
        raise ApiError(404, 'NOT_FOUND')
    return values(row)


def remove(session, actor_id, collection, entry_id):
    admin(session, actor_id)
    row = locked(session, actor_id, resource(collection), entry_id)
    session.delete(row)
    session.flush()


def listing(session, actor_id, collection, query):
    admin(session, actor_id)
    model = resource(collection)
    statement = select(model)
    if query.name is not None:
        statement = statement.where(func.strpos(func.lower(model.name), func.lower(query.name)) > 0)
    if collection == 'models':
        for field in ('brand_id', 'category'):
            if getattr(query, field) is not None:
                statement = statement.where(getattr(model, field) == getattr(query, field))
    return page(session, statement, query)


class Catalog:
    def __init__(self, settings, session_factory):
        self.settings = settings
        self.session_factory = session_factory

    def _run(self, actor_id, service, *args):
        try:
            return run_operation(self.session_factory, actor_id, 'catalog', service, *args)
        except IntegrityError as error:
            state, constraint = error.orig.sqlstate, error.orig.diag.constraint_name
            if state == '23505' and constraint in {'brands_name_normalized', 'models_name_normalized'}:
                raise ApiError(409, 'RESOURCE_EXISTS', field='name') from None
            if state == '23503':
                if service == save_model and constraint == 'models_brand_id_fkey':
                    raise ApiError(422, 'INVALID_REFERENCE', field='brand_id') from None
                if service == remove and constraint in {'models_brand_id_fkey', 'vehicles_model_id_fkey'}:
                    raise ApiError(409, 'RESOURCE_IN_USE') from None
            raise

    def page(self, actor_id, collection, query):
        return self._run(actor_id, listing, collection, query)

    def card(self, actor_id, collection, entry_id):
        return self._run(actor_id, get_card, collection, entry_id)

    def save_brand(self, actor_id, body, entry_id=None):
        return self._run(actor_id, save_brand, body, entry_id)

    def save_model(self, actor_id, body, entry_id=None):
        return self._run(actor_id, save_model, body, entry_id)

    def delete(self, actor_id, collection, entry_id):
        self._run(actor_id, remove, collection, entry_id)
