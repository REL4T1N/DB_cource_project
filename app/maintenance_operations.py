"""Opt-in maintenance operations; PostgreSQL owns constraints and audit triggers.

Use within operation(), or use run_* to return a receipt only after commit.
Lock order is vehicle → maintenance, shared with the SQL implementation.
"""
from sqlalchemy import func, select, text

from app.orm import Maintenance, Rental, User, Vehicle
from app.rental_start import locked, reject
from app.transactions import run_operation


def authorize(session, actor_id, request_key):
    actor = session.scalar(select(User).where(User.id == actor_id)
                           .execution_options(populate_existing=True))
    if actor is None:
        reject('NOT_FOUND', 'actor_id')
    if actor.role != 'admin':
        reject('FORBIDDEN', 'actor_id')
    if request_key is None:
        reject('REQUEST_KEY_REQUIRED', 'request_key')


def open_receipt(job):
    return dict(maintenance_id=job.id, selected_vehicle_id=job.vehicle_id,
                origin=job.origin, saved_reason=job.reason, opened_at=job.opened_at,
                vehicle_status='maintenance')


def close_receipt(job):
    return dict(closed_maintenance_id=job.id, vehicle_id=job.vehicle_id,
                closed_at=job.closed_at, close_km=job.close_km,
                close_fuel=job.close_fuel, vehicle_status='available')


def open_maintenance(session, actor_id, vehicle_id, reason, request_key):
    authorize(session, actor_id, request_key)
    # Match SQL btrim (spaces only), including its NULL behavior.
    reason = session.scalar(select(func.btrim(reason)))
    car = None
    for after_lock in (False, True):
        job = session.scalar(select(Maintenance).where(
            Maintenance.opened_by == actor_id, Maintenance.open_key == request_key)
            .execution_options(populate_existing=True))
        if job is not None:
            if job.vehicle_id != vehicle_id or job.reason != reason:
                reject('KEY_REUSED', 'request_key')
            return open_receipt(job)
        if after_lock:
            break
        car = locked(session, Vehicle, Vehicle.id == vehicle_id)
        if car is None:
            reject('NOT_FOUND', 'vehicle_id')
    if (car.status != 'available' or active_rental(session, car.id)
        or session.scalar(select(Maintenance.id).where(
            Maintenance.vehicle_id == car.id, Maintenance.closed_at.is_(None)).limit(1))):
        reject('VEHICLE_UNAVAILABLE', 'vehicle_id')
    if reason is None or reason == '':
        reject('REASON_REQUIRED', 'reason')
    set_actor(session, actor_id)
    job = Maintenance(vehicle_id=car.id, opened_by=actor_id, origin='manual',
                      reason=reason, open_key=request_key,
                      opened_at=session.scalar(select(func.clock_timestamp())))
    session.add(job)
    session.flush()
    car.status = 'maintenance'
    session.flush()
    return open_receipt(job)


def active_rental(session, vehicle_id):
    return session.scalar(select(Rental.id).where(
        Rental.vehicle_id == vehicle_id, Rental.status == 'active').limit(1))


def set_actor(session, actor_id):
    session.execute(text("SELECT set_config('app.actor_id', :actor, true)"),
                    {'actor': str(actor_id)})


def close_maintenance(session, actor_id, maintenance_id, end_km, end_fuel, request_key):
    authorize(session, actor_id, request_key)
    car = job = None
    for after_lock in (False, True):
        previous = session.scalar(select(Maintenance).where(
            Maintenance.closed_by == actor_id, Maintenance.close_key == request_key)
            .execution_options(populate_existing=True))
        if previous is not None:
            if (previous.id != maintenance_id or previous.close_km != end_km
                    or previous.close_fuel != end_fuel):
                reject('KEY_REUSED', 'request_key')
            return close_receipt(previous)
        if after_lock:
            break
        job = session.scalar(select(Maintenance).where(Maintenance.id == maintenance_id)
                             .execution_options(populate_existing=True))
        if job is None:
            reject('NOT_FOUND', 'maintenance_id')
        car = locked(session, Vehicle, Vehicle.id == job.vehicle_id)
        job = locked(session, Maintenance, Maintenance.id == maintenance_id)
        if job is None:
            reject('NOT_FOUND', 'maintenance_id')
    if job.closed_at is not None:
        reject('ALREADY_CLOSED', 'maintenance_id')
    if car.status != 'maintenance' or active_rental(session, car.id):
        reject('VEHICLE_UNAVAILABLE', 'vehicle_id')
    if type(end_km) is not int or end_km < car.kilometrage:
        reject('INVALID_ODOMETER', 'end_km')
    if type(end_fuel) is not int or not 0 <= end_fuel <= 100:
        reject('INVALID_FUEL', 'end_fuel')
    if end_fuel < 15:
        reject('FUEL_TOO_LOW', 'end_fuel')
    set_actor(session, actor_id)
    job.closed_by, job.close_key = actor_id, request_key
    job.closed_at = session.scalar(select(func.clock_timestamp()))
    job.close_km, job.close_fuel = end_km, end_fuel
    session.flush()
    car.status, car.kilometrage, car.fuel_level = 'available', end_km, end_fuel
    session.flush()
    return close_receipt(job)


def run_open_maintenance(session_factory, actor_id, vehicle_id, reason, request_key):
    return run_operation(session_factory, actor_id, 'open_maintenance', open_maintenance,
                         vehicle_id, reason, request_key)


def run_close_maintenance(session_factory, actor_id, maintenance_id, end_km, end_fuel, request_key):
    return run_operation(session_factory, actor_id, 'close_maintenance', close_maintenance,
                         maintenance_id, end_km, end_fuel, request_key)
