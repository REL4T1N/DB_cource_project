"""Account read projections over SQL-owned tables."""
from sqlalchemy import select

from app.orm import DrivingLicense, User


def user_profile(session, user_id):
    row = session.execute(select(
        User.id, User.full_name, User.birth_date, User.phone, User.email, User.role,
        User.verification_status, User.review_version, User.review_submitted_at,
        User.decision_by, User.decision_at, User.decision_reason, User.rating,
        select(DrivingLicense.user_id).where(DrivingLicense.user_id == User.id)
        .exists().label('has_driving_license'),
    ).where(User.id == user_id)).mappings().first()
    result = dict(row) if row is not None else None
    return result

