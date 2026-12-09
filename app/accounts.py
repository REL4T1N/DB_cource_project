"""Account services over SQL-owned tables; document submission is still legacy."""
import re

from sqlalchemy import Date, cast, func, insert, null, select
from sqlalchemy.exc import IntegrityError

from app.database import call_function
from app.errors import ApiError
from app.orm import DrivingLicense, User
from app.transactions import run_anonymous_operation


def account_conflict(error):
    return (getattr(error.orig, 'sqlstate', None) == '23505'
            and getattr(getattr(error.orig, 'diag', None), 'constraint_name', None)
            in {'users_email_key', 'users_phone_key'})


def account_values(session, request, password_hash):
    """Keep PostgreSQL normalization and its clock after API validation."""
    name, email, today = session.execute(select(
        func.btrim(request.full_name), func.lower(func.btrim(request.email)),
        cast(func.timezone('Europe/Moscow', func.clock_timestamp()), Date),
    )).one()
    invalid = next((field for field, valid in (
        ('full_name', bool(name)),
        ('birth_date', request.birth_date is not None and request.birth_date < today),
        ('phone', isinstance(request.phone, str)
         and re.fullmatch(r'\+[1-9][0-9]{7,14}', request.phone) is not None),
        ('email', bool(email) and email.find('@') >= 1),
        ('password', isinstance(password_hash, str) and password_hash.startswith('$argon2id$')),
    ) if not valid), None)
    if invalid:
        # Match the SQL validation response, without echoing any input.
        raise ApiError(422, 'VALIDATION_ERROR', errors=[{
            'loc': ['body', invalid], 'type': 'value_error', 'msg': 'Invalid account value'}])
    return dict(full_name=name, birth_date=request.birth_date, phone=request.phone,
                email=email, password_hash=password_hash)


def register_client(session, request, password_hash):
    # Role and status come from SQL defaults. The backend cannot INSERT those columns.
    # ORM DML keeps unset nullable review fields out of INSERT as well; the
    # backend has no write privileges on those fields.
    row = session.execute(insert(User).values(**account_values(session, request, password_hash))
                          .returning(User.id, User.role, User.verification_status)).mappings().one()
    return dict(row)


def provision_admin(session, request, password_hash):
    """Operator-only insert; a conflict never updates an existing account."""
    values = account_values(session, request, password_hash)
    try:
        with session.begin_nested():
            # SQL NULL is explicit: the ORM must not substitute the pending default.
            user = User(**values, role='admin', verification_status=null())
            session.add(user)
            session.flush()
        return {'id': user.id, 'created': True}
    except IntegrityError as error:
        if not account_conflict(error):
            raise
    existing = session.scalars(select(User).where(User.email == values['email'])
                               .with_for_update().execution_options(populate_existing=True)).first()
    if existing is not None and existing.role == 'admin' and existing.phone == values['phone']:
        return {'id': existing.id, 'created': False}
    raise ApiError(409, 'ACCOUNT_EXISTS')


class Accounts:
    def __init__(self, settings, session_factory):
        self.settings = settings
        self.session_factory = session_factory

    def register(self, request, password_hash):
        try:
            return run_anonymous_operation(self.session_factory, register_client, request, password_hash)
        except IntegrityError as error:
            if account_conflict(error):
                raise ApiError(409, 'ACCOUNT_EXISTS') from None
            raise

    def credentials(self, email):
        with self.session_factory.begin() as session:
            row = session.execute(select(User.id, User.password_hash).where(
                User.email == func.lower(func.btrim(email)))).mappings().first()
            result = dict(row) if row is not None else None
        return result

    def profile(self, user_id):
        with self.session_factory.begin() as session:
            row = session.execute(select(
                User.id, User.full_name, User.birth_date, User.phone, User.email, User.role,
                User.verification_status, User.review_version, User.review_submitted_at,
                User.decision_by, User.decision_at, User.decision_reason, User.rating,
                select(DrivingLicense.user_id).where(DrivingLicense.user_id == User.id)
                .exists().label('has_driving_license'),
            ).where(User.id == user_id)).mappings().first()
            result = dict(row) if row is not None else None
        return result

    def submit_license(self, actor_id, request):
        result = call_function(self.settings, "submit_driving_license", (
            actor_id, request.driving_license_id, request.issue_date, request.expiration_date,
            request.categories))
        profile = result["profile"]
        return {**profile, "next_action": next_action(profile)}


def next_action(profile):
    if profile["role"] == "admin":
        return "admin_workspace"
    status = profile["verification_status"]
    if status == "blocked":
        return "contact_admin"
    if status == "rejected":
        return "correct_license"
    if status == "verified":
        return "choose_vehicle"
    return "wait_for_review" if profile["has_driving_license"] else "submit_license"
