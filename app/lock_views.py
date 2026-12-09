"""Read projections for row locks on tables managed by other workflows."""
from sqlalchemy import column, select, table

from app.orm import SCHEMA


users = table("lock_users", column("id"), column("role"), column("birth_date"), column("verification_status"), schema=SCHEMA)

driving_licenses = table("lock_driving_licenses", column("id"), column("user_id"), column("issue_date"), column("expiration_date"), schema=SCHEMA)

license_categories = table("lock_license_categories", column("license_id"), column("category"), schema=SCHEMA)

models = table("lock_models", column("id"), column("category"), schema=SCHEMA)

tariffs = table("lock_tariffs", column("id"), column("enabled"), column("billing_mode"), column("unit_rate"), schema=SCHEMA)

services = table("lock_services", column("id"), column("enabled"), column("price"), schema=SCHEMA)

promocodes = table("lock_promocodes", column("id"), column("code"), column("enabled"), column("percent"), column("valid_from"), column("valid_until"), schema=SCHEMA)

def lock_client(session, actor_id):
    return session.execute(select(users).where(users.c.id == actor_id).with_for_update()).one_or_none()


def shared(session, relation, predicate):
    return session.execute(select(relation).where(predicate).with_for_update(read=True)).one_or_none()
