"""Opt-in Python payment simulator, using the SQL path's trusted configuration.

No request parameter selects an outcome. Deployment/service credentials may read
the singleton; only the database owner or an authorized operator may change it.
HTTP still uses SQL. These helpers never commit or open a second Session.
"""
from sqlalchemy import select

from app.orm import Payment, PaymentSimulatorConfig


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
