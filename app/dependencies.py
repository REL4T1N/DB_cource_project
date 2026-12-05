"""Current identity for every protected route, resolved from JWT and fresh DB data."""
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.accounts import Accounts, next_action
from app.errors import ApiError
from app.security import Tokens


bearer = HTTPBearer(auto_error=False, scheme_name="BearerAuth",
                    description="Вставьте access_token из POST /auth/login")


def get_accounts(request: Request):
    return request.app.state.accounts


def get_tokens(request: Request):
    return request.app.state.tokens


def get_administration(request: Request):
    return request.app.state.administration


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    accounts: Annotated[Accounts, Depends(get_accounts)],
    tokens: Annotated[Tokens, Depends(get_tokens)],
):
    if credentials is None:
        raise ApiError(401, "INVALID_TOKEN", headers={"WWW-Authenticate": "Bearer"})
    actor_id = tokens.actor_id(credentials.credentials)
    profile = accounts.profile(actor_id)
    if profile is None:
        raise ApiError(401, "INVALID_TOKEN", headers={"WWW-Authenticate": "Bearer"})
    return {**profile, "next_action": next_action(profile)}


def admin_user(user: Annotated[dict, Depends(current_user)]):
    if user["role"] != "admin":
        raise ApiError(403, "FORBIDDEN")
    return user


def document_user(user: Annotated[dict, Depends(current_user)]):
    if user["role"] != "client":
        raise ApiError(403, "FORBIDDEN")
    if user["verification_status"] == "blocked":
        raise ApiError(403, "DRIVER_NOT_ELIGIBLE")
    return user
