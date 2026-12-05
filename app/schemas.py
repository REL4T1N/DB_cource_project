from datetime import date, datetime
from decimal import Decimal
import re
from typing import Literal
from zoneinfo import ZoneInfo

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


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
