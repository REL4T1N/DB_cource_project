"""Client access changes share the user lock and SQL audit used by review."""
from sqlalchemy import func, select

from app.account_queries import user_profile
from app.errors import ApiError
from app.orm import DrivingLicense
from app.verifications import admin, audit_event, locked_user


def set_client_block(session, actor_id, user_id, expected_version, blocked, reason):
    admin(session, actor_id)
    user = locked_user(session, user_id)
    if user is None or user.role != 'client':
        raise ApiError(404, 'NOT_FOUND')
    # A role read before the client lock may be stale after waiting.
    admin(session, actor_id)
    normalized_reason = session.scalar(select(func.nullif(func.btrim(reason), '')))
    if (type(expected_version) is not int or expected_version < 0 or type(blocked) is not bool
            or (blocked and normalized_reason is None) or (not blocked and reason is not None)):
        raise ApiError(422, 'INVALID_REVIEW')
    if (user.review_version != expected_version
            or (blocked and user.verification_status not in {'pending', 'verified', 'rejected'})
            or (not blocked and user.verification_status != 'blocked')):
        raise ApiError(409, 'REVIEW_CHANGED')
    changed_at = session.scalar(select(func.clock_timestamp()))
    # Blocking preserves the original application time; unblocking with a
    # document starts a new pending review, even if the document has expired.
    submitted_at = user.review_submitted_at
    if not blocked:
        has_license = session.scalar(select(select(DrivingLicense.user_id)
            .where(DrivingLicense.user_id == user_id).exists()))
        submitted_at = changed_at if has_license else None
    audit_event(session, 'block_client' if blocked else 'unblock_client')
    user.verification_status = 'blocked' if blocked else 'pending'
    user.review_version += 1
    user.review_submitted_at = submitted_at
    user.decision_by = actor_id if blocked else None
    user.decision_at = changed_at if blocked else None
    user.decision_reason = normalized_reason if blocked else None
    session.flush()
    audit_event(session, '')
    return user_profile(session, user_id)
