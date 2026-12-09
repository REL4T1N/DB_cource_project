"""Opt-in Python start operation; the HTTP API still calls the SQL function.

Call start_rental inside transactions.operation, or use run_start_rental for a
committed result with bounded whole-transaction retries. No DDL or SQL business
function is called here. PostgreSQL retains constraints and audit triggers.
"""
import time
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import load_only

from app.database import START_CONFLICTS
from app.errors import ApiError
from app import lock_views as views
from app.lock_views import lock_client
from app.orm import (Maintenance, Payment,
                     Rental, RentalService,
                     UserPromocode, Vehicle)
from app.transactions import operation


def reject(code, field):
    status = {
        'NOT_FOUND': 404, 'TARIFF_NOT_FOUND': 404, 'FORBIDDEN': 403,
        'DRIVER_NOT_ELIGIBLE': 403, 'ACTIVE_RENTAL': 409,
        'OUTSTANDING_DEBT': 409, 'VEHICLE_UNAVAILABLE': 409,
        'TARIFF_UNAVAILABLE': 409, 'KEY_REUSED': 409,
        'FUEL_TOO_LOW': 409, 'ALREADY_CLOSED': 409, 'RENTAL_NOT_COMPLETED': 409, 'ALREADY_PAID': 409,
    }.get(code, 422)
    raise ApiError(status, code, field=field)


def locked(session, model, *conditions):
    # populate_existing is essential if the caller has already loaded the row:
    # READ COMMITTED alone does not refresh SQLAlchemy's identity map.
    query = select(model).where(*conditions).with_for_update()
    if model is Vehicle:
        query = query.options(load_only(Vehicle.id, Vehicle.model_id, Vehicle.kilometrage,
                                        Vehicle.status, Vehicle.fuel_level))
    return session.scalar(query.execution_options(populate_existing=True))


def snapshots(session, trip):
    services = session.execute(select(RentalService.service_id, RentalService.unit_price)
                               .where(RentalService.rental_id == trip.id)
                               .order_by(RentalService.service_id)).all()
    return dict(rental_id=trip.id, status='active', start_time=trip.start_time,
                start_km=trip.start_km, start_fuel=trip.start_fuel,
                selected_vehicle_id=trip.vehicle_id, selected_tariff_id=trip.tariff_id,
                billing_mode=trip.billing_mode, unit_rate=trip.unit_rate,
                discount_pct=trip.discount_pct,
                service_snapshots=[dict(service_id=i, unit_price=p) for i, p in services])


def start_rental(session, actor_id, vehicle_id, tariff_id, service_ids, promo_code, request_key):
    """Build the SQL-compatible value result; caller commits before publishing it.

    IDs/UUID use the same typed boundary as SQL; service arrays and promo text
    are normalized here. On any failure the caller must roll back the entire
    operation. Lock order: client, car, assignment, license/categories, model,
    tariff, services by id, promo. Absence of maintenance is protected by the car.
    """
    client = lock_client(session, actor_id)
    if client is None:
        reject('NOT_FOUND', 'actor_id')
    if client.role != 'client':
        reject('FORBIDDEN', 'actor_id')
    if request_key is None:
        reject('REQUEST_KEY_REQUIRED', 'request_key')
    services = [] if service_ids is None else list(service_ids)
    if any(type(i) is not int for i in services):
        reject('INVALID_SERVICES', 'service_ids')
    if len(set(services)) != len(services):
        reject('DUPLICATE_SERVICES', 'service_ids')
    services.sort()
    # Preserve the database's collation/case rules (Python upper differs for ß),
    # and btrim's space-only trimming. This is normalization, not a SQL service call.
    code = session.scalar(select(func.nullif(func.upper(func.btrim(promo_code)), '')))
    payload = dict(vehicle_id=vehicle_id, tariff_id=tariff_id, service_ids=services, promo_code=code)
    trip = session.scalar(select(Rental).where(
        Rental.user_id == actor_id, Rental.start_key == request_key)
        .execution_options(populate_existing=True))
    if trip is not None:
        if trip.start_payload != payload:
            reject('KEY_REUSED', 'request_key')
        return snapshots(session, trip)
    if tariff_id is None:
        reject('TARIFF_REQUIRED', 'tariff_id')
    if client.verification_status != 'verified':
        reject('DRIVER_NOT_ELIGIBLE', 'verification_status')
    if session.scalar(select(Rental.id).where(Rental.user_id == actor_id, Rental.status == 'active').limit(1)):
        reject('ACTIVE_RENTAL', 'actor_id')
    paid = select(func.coalesce(func.sum(Payment.amount), 0)).where(
        Payment.rental_id == Rental.id, Payment.status == 'succeeded').correlate(Rental).scalar_subquery()
    if session.scalar(select(Rental.id).where(Rental.user_id == actor_id,
                      Rental.status == 'completed', Rental.price > paid).limit(1)):
        reject('OUTSTANDING_DEBT', 'actor_id')
    car = locked(session, Vehicle, Vehicle.id == vehicle_id)
    if car is None:
        reject('NOT_FOUND', 'vehicle_id')
    if (car.status != 'available' or car.fuel_level < 15
        or session.scalar(select(Maintenance.id).where(Maintenance.vehicle_id == vehicle_id,
                                                       Maintenance.closed_at.is_(None)).limit(1))
        or session.scalar(select(Rental.id).where(Rental.vehicle_id == vehicle_id,
                                                  Rental.status == 'active').limit(1))):
        reject('VEHICLE_UNAVAILABLE', 'vehicle_id')
    assignment = None
    if code is not None:
        promo_id = session.scalar(select(views.promocodes.c.id).where(views.promocodes.c.code == code))
        assignment = locked(session, UserPromocode, UserPromocode.user_id == actor_id,
                            UserPromocode.promocode_id == promo_id)
        if assignment is None:
            reject('INVALID_PROMOCODE', 'promo_code')
    license_row = views.shared(session, views.driving_licenses, views.driving_licenses.c.user_id == actor_id)
    categories = session.scalars(select(views.license_categories.c.category).where(
        views.license_categories.c.license_id == (license_row.id if license_row else None))
        .order_by(views.license_categories.c.category).with_for_update(read=True)).all()
    model = views.shared(session, views.models, views.models.c.id == car.model_id)
    tariff = views.shared(session, views.tariffs, views.tariffs.c.id == tariff_id)
    if tariff is None:
        reject('TARIFF_NOT_FOUND', 'tariff_id')
    if not tariff.enabled:
        reject('TARIFF_UNAVAILABLE', 'tariff_id')
    service_rows = session.execute(select(views.services).where(views.services.c.id.in_(services))
        .order_by(views.services.c.id).with_for_update(read=True)).all()
    if len(service_rows) != len(services) or any(not s.enabled for s in service_rows):
        reject('INVALID_SERVICES', 'service_ids')
    promo = views.shared(session, views.promocodes, views.promocodes.c.id == assignment.promocode_id) if assignment else None
    started = session.scalar(select(func.clock_timestamp()))
    today = started.astimezone(ZoneInfo('Europe/Moscow')).date()
    # Match PostgreSQL's date - interval '18 years', including February 29.
    cutoff_day = min(today.day, 28) if today.month == 2 else today.day
    adult_cutoff = today.replace(year=today.year - 18, day=cutoff_day)
    if (client.birth_date > adult_cutoff or license_row is None
        or not license_row.issue_date <= today <= license_row.expiration_date
        or model.category not in categories):
        reject('DRIVER_NOT_ELIGIBLE', 'driving_license')
    if code is not None and (promo is None or promo.code != code or not promo.enabled
        or assignment.used_at is not None or assignment.rental_id is not None
        or assignment.assigned_at > started or not promo.valid_from <= started < promo.valid_until):
        reject('INVALID_PROMOCODE', 'promo_code')
    session.execute(text("SELECT set_config('app.actor_id', :actor, true)"), {'actor': str(actor_id)})
    trip = Rental(user_id=actor_id, vehicle_id=vehicle_id, tariff_id=tariff_id,
                  start_time=started, status='active', start_km=car.kilometrage,
                  start_fuel=car.fuel_level, billing_mode=tariff.billing_mode,
                  unit_rate=tariff.unit_rate, discount_pct=promo.percent if promo else Decimal(0),
                  start_key=request_key, start_payload=payload)
    session.add(trip)
    session.flush()
    session.add_all([RentalService(rental_id=trip.id, service_id=s.id, unit_price=s.price) for s in service_rows])
    if assignment:
        assignment.rental_id, assignment.used_at = trip.id, started
    car.status = 'rented'
    session.flush()
    return snapshots(session, trip)


def run_start_rental(session_factory, actor_id, vehicle_id, tariff_id, service_ids, promo_code, request_key):
    """Return only after commit; retry only known conflicts in fresh Sessions.

    Unexpected constraints/SQL errors propagate after rollback. This wrapper
    does not grant the restricted API role direct table access; API cutover and
    dedicated service privileges are a later migration stage.
    """
    for attempt in range(3):
        try:
            with operation(session_factory, actor_id) as session:
                result = start_rental(session, actor_id, vehicle_id, tariff_id,
                                      service_ids, promo_code, request_key)
            return result
        except DBAPIError as error:
            state = getattr(error.orig, 'sqlstate', None)
            constraint = getattr(getattr(error.orig, 'diag', None), 'constraint_name', None)
            conflict = START_CONFLICTS.get(constraint) if state == '23505' else None
            if conflict is None and state not in {'40001', '40P01'}:
                raise
            if attempt == 2:
                if conflict is not None:
                    reject(conflict, {'KEY_REUSED': 'request_key', 'ACTIVE_RENTAL': 'actor_id',
                                      'VEHICLE_UNAVAILABLE': 'vehicle_id'}[conflict])
                raise ApiError(503, 'TEMPORARILY_UNAVAILABLE') from None
            time.sleep(0.025 * (attempt + 1))
