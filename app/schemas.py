from datetime import date, datetime
from decimal import Decimal
import re
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, SecretStr, field_validator, model_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EmailInput(Input):
    email: str = Field(json_schema_extra={"format": "email"}, examples=["anna@example.test"])

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        try:
            # .test is part of the course data; no DNS or external mail service is used.
            return validate_email(value.strip().lower(), check_deliverability=False,
                                  test_environment=True).normalized.lower()
        except EmailNotValidError:
            raise ValueError("Invalid email address") from None


class RegisterRequest(EmailInput):
    full_name: str = Field(examples=["Анна Петрова"])
    birth_date: date = Field(examples=["2001-04-12"])
    phone: str = Field(examples=["+79990000001"])
    password: SecretStr = Field(min_length=12, max_length=128)

    @field_validator("full_name")
    @classmethod
    def nonempty_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Full name must not be empty")
        return value

    @field_validator("birth_date", mode="before")
    @classmethod
    def past_birth_date(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("Birth date must use YYYY-MM-DD")
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            raise ValueError("Invalid birth date") from None
        if parsed >= datetime.now(ZoneInfo("Europe/Moscow")).date():
            raise ValueError("Birth date must be in the past")
        return parsed

    @field_validator("phone")
    @classmethod
    def normalize_phone(cls, value):
        normalized = re.sub(r"[\s()\-]", "", value)
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", normalized):
            raise ValueError("Phone must use international format")
        return normalized


class LoginRequest(EmailInput):
    password: SecretStr


class NoQuery(Input):
    pass


class Registration(BaseModel):
    id: int
    role: Literal["client"]
    verification_status: Literal["pending"]
    next_action: Literal["login"] = "login"


class Token(BaseModel):
    access_token: str = Field(repr=False)
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class Profile(BaseModel):
    id: int
    full_name: str
    birth_date: date
    phone: str
    email: str
    role: Literal["client", "admin"]
    verification_status: Literal["pending", "verified", "rejected", "blocked"] | None
    review_version: int
    review_submitted_at: datetime | None
    decision_by: int | None
    decision_at: datetime | None
    decision_reason: str | None
    rating: Decimal | None
    has_driving_license: bool
    next_action: Literal["submit_license", "wait_for_review", "correct_license",
                         "choose_vehicle", "contact_admin", "admin_workspace"]


class Error(BaseModel):
    code: str
    field: str | None = None


class ValidationIssue(BaseModel):
    loc: list[str | int]
    type: str
    msg: str


class ValidationErrorResponse(BaseModel):
    code: Literal["VALIDATION_ERROR"] = "VALIDATION_ERROR"
    errors: list[ValidationIssue]


class PageQuery(Input):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)

    @field_validator("limit", "offset", mode="before")
    @classmethod
    def decimal_integer(cls, value):
        if isinstance(value, str):
            if not re.fullmatch(r"[0-9]+", value):
                raise ValueError("Use a nonnegative decimal integer")
            try:
                return int(value)
            except ValueError:
                raise ValueError("Integer is outside the allowed range") from None
        return value


class VerificationQuery(PageQuery):
    status: Literal["pending", "verified", "rejected", "blocked"] = "pending"
    sort: Literal["id", "-id", "review_submitted_at", "-review_submitted_at"] = "review_submitted_at"


class VerificationSummary(BaseModel):
    id: int
    full_name: str
    birth_date: date
    verification_status: Literal["pending", "verified", "rejected", "blocked"]
    review_version: int
    review_submitted_at: datetime


class VerificationPage(BaseModel):
    items: list[VerificationSummary]
    limit: int
    offset: int
    total: int


def identifier(value):
    if isinstance(value, str):
        if not re.fullmatch(r"[0-9]+", value):
            raise ValueError("Use a positive decimal identifier")
        try:
            return int(value)
        except ValueError:
            raise ValueError("Identifier is outside the allowed range") from None
    if type(value) is not int:
        raise ValueError("Use an integer identifier")
    return value


PositiveId = Annotated[int, BeforeValidator(identifier), Field(ge=1, le=2**63 - 1)]


class DrivingLicenseRequest(Input):
    driving_license_id: str = Field(repr=False, examples=["DEMO-LICENSE-01"])
    issue_date: date = Field(examples=["2020-01-01"])
    expiration_date: date = Field(examples=["2030-01-01"])
    categories: list[str] = Field(min_length=1, examples=[["B"]])

    @field_validator("driving_license_id")
    @classmethod
    def nonempty_number(cls, value):
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("License number must not be empty or contain NUL")
        return value

    @field_validator("issue_date", "expiration_date", mode="before")
    @classmethod
    def iso_date(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("Date must use YYYY-MM-DD")
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError("Invalid date") from None

    @field_validator("categories")
    @classmethod
    def unique_categories(cls, values):
        if any(not re.fullmatch(r"[A-Z][A-Z0-9]*", value) for value in values):
            raise ValueError("Invalid license category")
        if len(set(values)) != len(values):
            raise ValueError("Categories must be unique")
        return sorted(values)

    @model_validator(mode="after")
    def valid_dates(self):
        today = datetime.now(ZoneInfo("Europe/Moscow")).date()
        if not (self.issue_date <= today <= self.expiration_date) or self.expiration_date <= self.issue_date:
            raise ValueError("License must be valid today with expiration after issue")
        return self


class VerificationDecisionRequest(Input):
    decision: Literal["approve", "reject"]
    expected_version: int = Field(ge=0, le=2**31 - 1)
    reason: str | None = Field(default=None, repr=False)

    @field_validator("reason")
    @classmethod
    def valid_reason(cls, value):
        if value is not None and "\x00" in value:
            raise ValueError("Reason must not contain NUL")
        return value

    @model_validator(mode="after")
    def rejection_reason(self):
        if self.reason is not None:
            self.reason = self.reason.strip() or None
        if self.decision == "reject" and self.reason is None:
            raise ValueError("A rejection reason is required")
        return self


class DrivingLicense(BaseModel):
    driving_license_id: str = Field(repr=False)
    issue_date: date
    expiration_date: date
    categories: list[str]


class VerificationCard(VerificationSummary):
    phone: str
    email: str
    decision_by: int | None
    decision_at: datetime | None
    decision_reason: str | None = Field(repr=False)
    driving_license: DrivingLicense


class VerificationDecision(BaseModel):
    id: int
    verification_status: Literal["verified", "rejected"]
    review_version: int
    review_submitted_at: datetime
    decision_by: int
    decision_at: datetime
    decision_reason: str | None = Field(repr=False)


class BlockClientRequest(Input):
    expected_version: int = Field(ge=0, le=2**31 - 1, examples=[2])
    reason: str = Field(repr=False, examples=['Нарушение условий сервиса'])

    @field_validator('reason')
    @classmethod
    def nonempty_reason(cls, value):
        value = value.strip()
        if not value or '\x00' in value:
            raise ValueError('Reason must not be empty or contain NUL')
        return value


class UnblockClientRequest(Input):
    expected_version: int = Field(ge=0, le=2**31 - 1, examples=[3])


class ClientAccessState(BaseModel):
    id: int
    verification_status: Literal['blocked', 'pending']
    review_version: int
    review_submitted_at: datetime | None
    decision_by: int | None
    decision_at: datetime | None
    decision_reason: str | None = Field(repr=False)
    has_driving_license: bool
    next_action: Literal['contact_admin', 'wait_for_review', 'submit_license']

    model_config = {'json_schema_extra': {'examples': [{
        'id': 12, 'verification_status': 'blocked', 'review_version': 3,
        'review_submitted_at': '2026-12-06T12:00:00+03:00', 'decision_by': 1,
        'decision_at': '2026-12-06T13:00:00+03:00', 'decision_reason': 'Нарушение условий сервиса',
        'has_driving_license': True, 'next_action': 'contact_admin'}, {
        'id': 12, 'verification_status': 'pending', 'review_version': 4,
        'review_submitted_at': '2026-12-06T14:00:00+03:00', 'decision_by': None,
        'decision_at': None, 'decision_reason': None, 'has_driving_license': True,
        'next_action': 'wait_for_review'}]}}
