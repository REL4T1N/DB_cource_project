"""Document review services. The SQL trigger owns the audit snapshots."""
import re

from sqlalchemy import Date, Text, cast, delete, exists, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.exc import IntegrityError

from app.account_queries import user_profile
from app.errors import ApiError
from app.orm import DrivingLicense, LicenseCategory, Rental, User


def admin(session, actor_id):
    if session.scalar(select(User.role).where(User.id == actor_id)) != 'admin':
        raise ApiError(403, 'FORBIDDEN')


def locked_user(session, user_id):
    return session.scalars(select(User).where(User.id == user_id).with_for_update()
                           .execution_options(populate_existing=True)).first()


def license_rows(session, user_id, *, shared=False):
    document = session.scalars(select(DrivingLicense).where(DrivingLicense.user_id == user_id)
                               .with_for_update(read=shared)
                               .execution_options(populate_existing=True)).first()
    categories = [] if document is None else list(session.scalars(select(LicenseCategory.category)
        .where(LicenseCategory.license_id == document.id).order_by(LicenseCategory.category)
        .with_for_update(read=shared)))
    return document, categories


def audit_event(session, event):
    session.execute(text("SELECT set_config('app.user_event', :event, true)"), {'event': event})


def submit_license(session, actor_id, request):
    user = locked_user(session, actor_id)
    if user is None:
        raise ApiError(404, 'NOT_FOUND')
    if user.role != 'client':
        raise ApiError(403, 'FORBIDDEN')
    if user.verification_status == 'blocked':
        raise ApiError(403, 'DRIVER_NOT_ELIGIBLE')
    if session.scalar(select(exists().where(Rental.user_id == actor_id, Rental.status == 'active'))):
        raise ApiError(409, 'ACTIVE_RENTAL')
    document, previous = license_rows(session, actor_id)
    number, today = session.execute(select(func.btrim(request.driving_license_id),
        cast(func.timezone('Europe/Moscow', func.clock_timestamp()), Date))).one()
    field = None
    if not number:
        field = 'driving_license_id'
    elif not (request.issue_date < request.expiration_date
              and request.issue_date <= today <= request.expiration_date):
        field = 'expiration_date'
    elif (not request.categories or len(set(request.categories)) != len(request.categories)
          or any(not re.fullmatch('[A-Z][A-Z0-9]*', c) for c in request.categories)):
        field = 'categories'
    if field:
        raise ApiError(422, 'INVALID_LICENSE', field=field)
    categories = list(session.scalars(select(func.unnest(cast(request.categories, ARRAY(Text)))
                                     .label('category')).order_by(text('category'))))
    if (document is not None and document.driving_license_id == number
            and document.issue_date == request.issue_date
            and document.expiration_date == request.expiration_date and previous == categories):
        return user_profile(session, actor_id)
    try:
        if document is None:
            document = DrivingLicense(user_id=actor_id, driving_license_id=number,
                issue_date=request.issue_date, expiration_date=request.expiration_date)
            session.add(document)
        else:
            document.driving_license_id = number
            document.issue_date = request.issue_date
            document.expiration_date = request.expiration_date
        session.flush()
    except IntegrityError as error:
        if (error.orig.sqlstate == '23505'
                and error.orig.diag.constraint_name == 'driving_licenses_driving_license_id_key'):
            raise ApiError(409, 'LICENSE_ALREADY_USED', field='driving_license_id') from None
        raise
    session.execute(delete(LicenseCategory).where(LicenseCategory.license_id == document.id))
    session.add_all(LicenseCategory(license_id=document.id, category=c) for c in categories)
    session.flush()
    audit_event(session, 'submit_license')
    user.verification_status = 'pending'
    user.review_version += 1
    user.review_submitted_at = session.scalar(select(func.clock_timestamp()))
    user.decision_by = user.decision_at = user.decision_reason = None
    session.flush()
    audit_event(session, '')
    return user_profile(session, actor_id)


def decide(session, actor_id, user_id, request):
    admin(session, actor_id)
    user = locked_user(session, user_id)
    if user is None or user.role != 'client':
        raise ApiError(404, 'NOT_FOUND')
    admin(session, actor_id)
    reason = session.scalar(select(func.nullif(func.btrim(request.reason), '')))
    if (request.expected_version is None or request.expected_version < 0
            or request.decision not in {'approve', 'reject'}
            or (request.decision == 'reject' and reason is None)):
        raise ApiError(422, 'INVALID_REVIEW')
    if (user.verification_status != 'pending' or user.review_version != request.expected_version
            or user.review_submitted_at is None):
        raise ApiError(409, 'REVIEW_CHANGED')
    document, categories = license_rows(session, user_id, shared=True)
    instant = select(func.clock_timestamp().label('instant')).cte('operation_time')
    moscow_date = cast(func.timezone('Europe/Moscow', instant.c.instant), Date)
    decided_at, today, oldest_birth = session.execute(select(instant.c.instant, moscow_date,
        cast(moscow_date - text("interval '18 years'"), Date))).one()
    if request.decision == 'approve' and (document is None or user.birth_date > oldest_birth
            or not document.issue_date <= today <= document.expiration_date
            or document.issue_date >= document.expiration_date or not categories):
        raise ApiError(422, 'INVALID_LICENSE')
    audit_event(session, 'decide_verification')
    user.verification_status = 'verified' if request.decision == 'approve' else 'rejected'
    user.review_version += 1
    user.decision_by, user.decision_at, user.decision_reason = actor_id, decided_at, reason
    session.flush()
    audit_event(session, '')
    return user_profile(session, user_id)


def queue(session, actor_id, query):
    admin(session, actor_id)
    columns = [User.id, User.full_name, User.birth_date, User.verification_status,
               User.review_version, User.review_submitted_at]
    eligible = select(*columns).where(User.role == 'client', User.verification_status == query.status,
        User.review_submitted_at.is_not(None),
        select(DrivingLicense.user_id).where(DrivingLicense.user_id == User.id).exists()).cte('eligible')
    order_column = eligible.c[query.sort.lstrip('-')]
    order = order_column.desc() if query.sort.startswith('-') else order_column.asc()
    page = select(eligible).order_by(order, eligible.c.id).limit(query.limit).offset(query.offset).cte('page')
    # One statement gives page and count the same READ COMMITTED snapshot, including empty pages.
    result = session.execute(select(select(func.count()).select_from(eligible).scalar_subquery(),
        select(func.coalesce(func.jsonb_agg(aggregate_order_by(func.to_jsonb(page.table_valued()),
            page.c[query.sort.lstrip('-')].desc() if query.sort.startswith('-') else page.c[query.sort], page.c.id)), text("'[]'::jsonb")))
        .select_from(page).scalar_subquery())).one()
    return dict(items=result[1], total=result[0], limit=query.limit, offset=query.offset)


def card(session, actor_id, user_id):
    admin(session, actor_id)
    # One statement keeps the document and its review version in the same snapshot.
    categories = select(func.coalesce(func.jsonb_agg(aggregate_order_by(LicenseCategory.category, LicenseCategory.category)), text("'[]'::jsonb")))\
        .where(LicenseCategory.license_id == DrivingLicense.id).correlate(DrivingLicense).scalar_subquery()
    row = session.execute(select(User, DrivingLicense, categories).join(
        DrivingLicense, DrivingLicense.user_id == User.id).where(User.id == user_id,
        User.role == 'client', User.review_submitted_at.is_not(None))).first()
    if row is None:
        raise ApiError(404, 'NOT_FOUND')
    user, document, categories = row
    fields = ('id', 'full_name', 'birth_date', 'phone', 'email', 'verification_status',
              'review_version', 'review_submitted_at', 'decision_by', 'decision_at', 'decision_reason')
    return {**{field: getattr(user, field) for field in fields}, 'driving_license': {
        'driving_license_id': document.driving_license_id, 'issue_date': document.issue_date,
        'expiration_date': document.expiration_date, 'categories': categories}}
