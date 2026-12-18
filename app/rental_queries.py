"""Owner-scoped rental cards over mapped tables in one database snapshot."""
from sqlalchemy import Text, cast, func, literal, select, true
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by

from app.errors import ApiError
from app.fleet_queries import page
from app.orm import Payment, Rental, RentalService, Service, User, Vehicle


def cards(user):
    # Separate aggregates prevent multiplication of services and payment attempts.
    # JSON money uses strings to avoid a Decimal -> float round trip in psycopg.
    services = select(func.coalesce(func.jsonb_agg(aggregate_order_by(
        func.jsonb_build_object('id', Service.id, 'name', Service.name,
                               'price', cast(RentalService.unit_price, Text)), Service.id)),
        literal([], type_=JSONB)).label('services')).select_from(RentalService)\
        .join(Service, Service.id == RentalService.service_id)\
        .where(RentalService.rental_id == Rental.id).correlate(Rental).lateral('service_totals')
    payments = select(
        func.coalesce(func.sum(Payment.amount).filter(Payment.status == 'succeeded'), 0).label('paid'),
        func.count().label('payment_attempts'),
        func.coalesce(func.jsonb_agg(aggregate_order_by(func.jsonb_build_object(
            'id', Payment.id, 'amount', cast(Payment.amount, Text), 'status', Payment.status,
            'attempted_at', Payment.attempted_at), Payment.attempted_at, Payment.id)),
            literal([], type_=JSONB)).label('payment_history'))\
        .where(Payment.rental_id == Rental.id).correlate(Rental).lateral('payment_totals')
    # Explicit public fields exclude idempotency keys and normalized request payloads.
    statement = select(Rental.id, Rental.user_id, Rental.vehicle_id, Rental.tariff_id,
        User.full_name, Vehicle.license_plate_number, Rental.status, Rental.start_time,
        Rental.end_time, Rental.start_km, Rental.end_km,
        (Rental.end_km - Rental.start_km).label('distance_km'),
        Rental.start_fuel, Rental.end_fuel, Rental.billing_mode, Rental.unit_rate,
        Rental.discount_pct, Rental.price, services.c.services, payments.c.paid,
        payments.c.payment_attempts, payments.c.payment_history,
        func.greatest(func.coalesce(Rental.price, 0) - payments.c.paid, 0).label('debt'))\
        .join(User, User.id == Rental.user_id).join(Vehicle, Vehicle.id == Rental.vehicle_id)\
        .outerjoin(services, true()).outerjoin(payments, true())
    if user['role'] != 'admin':
        statement = statement.where(Rental.user_id == user['id'])
    return statement


def history(session, user, query):
    statement = cards(user)
    for field in ('status', 'vehicle_id', 'user_id'):
        value = getattr(query, field)
        if value is not None:
            statement = statement.where(getattr(Rental, field) == value)
    if query.from_time is not None:
        statement = statement.where(Rental.start_time >= query.from_time)
    if query.to_time is not None:
        statement = statement.where(Rental.start_time < query.to_time)
    return page(session, statement, query, reverse_tie=True)


def card(session, user, rental_id):
    row = session.execute(cards(user).where(Rental.id == rental_id)).mappings().one_or_none()
    if row is None:
        raise ApiError(404, 'NOT_FOUND', field='rental_id')
    return dict(row)
