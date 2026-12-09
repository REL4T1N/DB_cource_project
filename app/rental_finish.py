"""Opt-in Python return operation; result fields match SQL finish_rental."""
from decimal import Decimal

from sqlalchemy import func, select, text

from app.lock_views import lock_client
from app.orm import Maintenance, Payment, Rental, RentalService, Vehicle
from app.payments import record_payment
from app.pricing import calculate_price
from app.rental_start import locked, reject
from app.transactions import run_operation


def finish_receipt(session, trip):
    payment = session.execute(select(Payment).where(
        Payment.rental_id == trip.id, Payment.request_key == trip.finish_key)
        .execution_options(populate_existing=True)).scalar_one()
    maintenance_id = session.scalar(select(Maintenance.id).where(
        Maintenance.source_rental_id == trip.id))
    return dict(finished_rental_id=trip.id, status='completed', end_time=trip.end_time,
                final_km=trip.end_km, final_fuel=trip.end_fuel,
                distance_km=trip.distance_km, price=trip.price, payment_id=payment.id,
                payment_status=payment.status,
                debt=Decimal(0) if payment.status == 'succeeded' else trip.price,
                vehicle_status='maintenance' if trip.end_fuel < 15 else 'available',
                maintenance_id=maintenance_id)


def finish_rental(session, actor_id, rental_id, end_km, end_fuel, request_key):
    """Use within operation(); lock client → car → rental and refresh after waits.

    Eligibility is deliberately not checked at return. Completed rows and their
    first payment reconstruct the original receipt, regardless of current debt,
    car state or subsequent trips. Caller must roll back on every exception.
    """
    client = lock_client(session, actor_id)
    if client is None:
        reject('NOT_FOUND', 'actor_id')
    if client.role != 'client':
        reject('FORBIDDEN', 'actor_id')
    trip = session.scalar(select(Rental).where(
        Rental.id == rental_id, Rental.user_id == actor_id)
        .execution_options(populate_existing=True))
    if trip is None:
        reject('NOT_FOUND', 'rental_id')
    if request_key is None:
        reject('REQUEST_KEY_REQUIRED', 'request_key')
    payload = dict(end_km=end_km, end_fuel=end_fuel)
    previous = session.scalar(select(Rental).where(
        Rental.user_id == actor_id, Rental.finish_key == request_key)
        .execution_options(populate_existing=True))
    if previous is not None:
        if previous.id != rental_id or previous.finish_payload != payload:
            reject('KEY_REUSED', 'request_key')
        return finish_receipt(session, previous)

    car = locked(session, Vehicle, Vehicle.id == trip.vehicle_id)
    trip = locked(session, Rental, Rental.id == rental_id, Rental.user_id == actor_id)
    if trip is None:
        reject('NOT_FOUND', 'rental_id')
    if trip.status != 'active':
        reject('ALREADY_CLOSED', 'rental_id')
    if car.status != 'rented' or session.scalar(select(Maintenance.id).where(
            Maintenance.vehicle_id == car.id, Maintenance.closed_at.is_(None)).limit(1)):
        reject('VEHICLE_UNAVAILABLE', 'vehicle_id')
    if type(end_km) is not int or end_km < max(trip.start_km, car.kilometrage):
        reject('INVALID_ODOMETER', 'end_km')
    if type(end_fuel) is not int or not 0 <= end_fuel <= 100:
        reject('INVALID_FUEL', 'end_fuel')
    finished = session.scalar(select(func.clock_timestamp()))
    elapsed = finished - trip.start_time
    seconds = (Decimal(elapsed.days * 86400 + elapsed.seconds)
               + Decimal(elapsed.microseconds) / 1000000)
    services = session.scalar(select(func.coalesce(func.sum(RentalService.unit_price), 0))
                              .where(RentalService.rental_id == trip.id))
    total = calculate_price(seconds, end_km - trip.start_km, trip.billing_mode,
                            trip.unit_rate, trip.discount_pct, services)
    session.execute(text("SELECT set_config('app.actor_id', :actor, true)"), {'actor': str(actor_id)})
    trip.status, trip.end_time = 'completed', finished
    trip.end_km, trip.end_fuel = end_km, end_fuel
    trip.distance_km, trip.price = end_km - trip.start_km, total
    trip.finish_key, trip.finish_payload = request_key, payload
    session.flush()
    record_payment(session, trip.id, total, finished, request_key)
    car.kilometrage, car.fuel_level = end_km, end_fuel
    car.status = 'maintenance' if end_fuel < 15 else 'available'
    session.flush()
    if end_fuel < 15:
        session.add(Maintenance(vehicle_id=car.id, source_rental_id=trip.id,
                                origin='auto_low_fuel', reason='low_fuel', opened_at=finished))
        session.flush()
    return finish_receipt(session, trip)


def run_finish_rental(session_factory, actor_id, rental_id, end_km, end_fuel, request_key):
    return run_operation(session_factory, actor_id, 'finish_rental', finish_rental,
                         rental_id, end_km, end_fuel, request_key)
