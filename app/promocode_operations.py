"""Promocode CRUD and one-time assignment in the caller's ORM transaction."""
from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import flag_modified

from app.catalog import locked
from app.errors import ApiError
from app.fleet_queries import page, values
from app.orm import Promocode, User, UserPromocode
from app.transactions import run_operation
from app.verifications import admin, locked_user


def save(session, actor_id, entry_id, changes):
    admin(session, actor_id)
    row = Promocode() if entry_id is None else locked(session, actor_id, Promocode, entry_id)
    changes = dict(changes)
    if 'code' in changes:
        changes['code'] = session.scalar(select(func.upper(func.btrim(changes['code']))))
        if not changes['code']:
            raise ApiError(422, 'INVALID_RESOURCE')
    if changes.get('valid_until', row.valid_until) <= changes.get('valid_from', row.valid_from):
        raise ApiError(422, 'INVALID_RESOURCE')
    for field, value in changes.items():
        setattr(row, field, value)
        if entry_id is not None:
            flag_modified(row, field)
    if entry_id is None:
        session.add(row)
    session.flush()
    # Return the database timezone representation, including on INSERT/PATCH.
    session.refresh(row)
    return values(row)


def card(session, actor_id, entry_id, remove):
    admin(session, actor_id)
    row = locked(session, actor_id, Promocode, entry_id)
    result = values(row)
    if remove:
        session.delete(row)
        session.flush()
    return result


def assign(session, actor_id, recipient_id, promo_id):
    admin(session, actor_id)
    recipient = locked_user(session, recipient_id)
    if recipient is None:
        raise ApiError(404, 'NOT_FOUND')
    admin(session, actor_id)
    if recipient.role != 'client':
        raise ApiError(422, 'INVALID_RECIPIENT')
    # Same order as start: user before assignment/promo. KEY SHARE prevents deletion.
    if session.scalar(select(Promocode.id).where(Promocode.id == promo_id)
                      .with_for_update(read=True, key_share=True)) is None:
        raise ApiError(404, 'NOT_FOUND')
    # Omit usage columns entirely: assignment has no INSERT privileges on them.
    row = session.scalars(insert(UserPromocode).values(user_id=recipient_id,
        promocode_id=promo_id, assigned_at=func.clock_timestamp()).returning(UserPromocode)).one()
    return values(row)


def listing(session, actor_id, personal, query):
    role = session.scalar(select(User.role).where(User.id == actor_id))
    if role != ('client' if personal else 'admin'):
        raise ApiError(403, 'FORBIDDEN')
    if personal:
        statement = select(Promocode, UserPromocode.assigned_at, UserPromocode.used_at,
            UserPromocode.rental_id).join(UserPromocode, UserPromocode.promocode_id == Promocode.id)\
            .where(UserPromocode.user_id == actor_id)
    else:
        statement = select(Promocode)
        if query.code is not None:
            statement = statement.where(Promocode.code == func.upper(func.btrim(query.code)))
        if query.enabled is not None:
            statement = statement.where(Promocode.enabled == query.enabled)
    return page(session, statement, query)


class Promocodes:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    def _run(self, actor_id, service, *args):
        try:
            return run_operation(self.session_factory, actor_id, 'promocodes', service, *args)
        except IntegrityError as error:
            state, constraint = error.orig.sqlstate, error.orig.diag.constraint_name
            if state == '23505' and constraint == 'promocodes_code_key':
                raise ApiError(409, 'RESOURCE_EXISTS') from None
            if state == '23505' and constraint == 'user_promocodes_pkey' and service == assign:
                raise ApiError(409, 'PROMOCODE_ALREADY_ASSIGNED') from None
            if (state == '23503' and constraint == 'user_promocodes_promocode_id_fkey'
                    and service == card and args[-1]):
                raise ApiError(409, 'RESOURCE_IN_USE') from None
            raise

    def save(self, actor_id, body, entry_id=None):
        return self._run(actor_id, save, entry_id, body.model_dump(exclude_unset=True))

    def card(self, actor_id, entry_id, *, remove=False):
        return self._run(actor_id, card, entry_id, remove)

    def assign(self, actor_id, recipient_id, promo_id):
        return self._run(actor_id, assign, recipient_id, promo_id)

    def page(self, actor_id, personal, query):
        return self._run(actor_id, listing, personal, query)
