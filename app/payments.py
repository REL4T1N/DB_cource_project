"""Opt-in Python payment simulator, using the SQL path's trusted configuration.

No request parameter selects an outcome. Deployment/service credentials may read
the singleton; only the database owner or an authorized operator may change it.
HTTP still uses SQL. These helpers never commit or open a second Session.
"""
from decimal import Decimal

from sqlalchemy import func, select, text

from app.lock_views import lock_client
from app.orm import Payment, PaymentSimulatorConfig, Rental
from app.rental_start import locked, reject
from app.transactions import run_operation


def simulate_payment(session, amount):
    # Read a scalar, not a possibly cached ORM entity. A missing singleton is a
    # technical error and must abort the entire operation, not invent an outcome.
    decline = session.execute(select(PaymentSimulatorConfig.decline).where(
        PaymentSimulatorConfig.singleton.is_(True))).scalar_one()
    return 'succeeded' if amount == 0 or not decline else 'failed'


def record_payment(session, rental_id, amount, attempted_at, request_key):
    payment = Payment(rental_id=rental_id, amount=amount,
                      status=simulate_payment(session, amount),
                      attempted_at=attempted_at, request_key=request_key)
    session.add(payment)
    session.flush()
    return payment


def retry_payment(session, actor_id, rental_id, request_key):
    """Lock client → rental, then read succeeded payments and charge all debt.

    Replay precedes debt/configuration checks: a failed key stays failed even
    after another attempt succeeds. There is no client-selected payment status.
    Caller commits or rolls back the entire operation, including flush errors.
    """
    client = lock_client(session, actor_id)
    if client is None:
        reject('NOT_FOUND', 'actor_id')
    if client.role != 'client':
        reject('FORBIDDEN', 'actor_id')
    trip = locked(session, Rental, Rental.id == rental_id, Rental.user_id == actor_id)
    if trip is None:
        reject('NOT_FOUND', 'rental_id')
    if request_key is None:
        reject('REQUEST_KEY_REQUIRED', 'request_key')
    payment = session.scalar(select(Payment).where(
        Payment.rental_id == rental_id, Payment.request_key == request_key)
        .execution_options(populate_existing=True))
    if payment is None:
        if trip.status != 'completed':
            reject('RENTAL_NOT_COMPLETED', 'rental_id')
        paid = session.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.rental_id == trip.id, Payment.status == 'succeeded'))
        owed = trip.price - paid
        if owed <= 0:
            reject('ALREADY_PAID', 'rental_id')
        session.execute(text("SELECT set_config('app.actor_id', :actor, true)"), {'actor': str(actor_id)})
        attempted = session.scalar(select(func.clock_timestamp()))
        payment = record_payment(session, trip.id, owed, attempted, request_key)
    return dict(payment_id=payment.id, paid_rental_id=trip.id, amount=payment.amount,
                status=payment.status, attempted_at=payment.attempted_at,
                debt=Decimal(0) if payment.status == 'succeeded' else payment.amount)


def run_retry_payment(session_factory, actor_id, rental_id, request_key):
    return run_operation(session_factory, actor_id, 'retry_payment', retry_payment,
                         rental_id, request_key)
