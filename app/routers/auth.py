from typing import Annotated

from fastapi import APIRouter, Depends, Query
from app.accounts import Accounts
from app.dependencies import current_user, document_user, get_accounts, get_tokens
from app.errors import ApiError
from app.schemas import (DrivingLicenseRequest, Error, LoginRequest, NoQuery, Profile, RegisterRequest,
                         Registration, Token, ValidationErrorResponse)
from app.security import Tokens, hash_password, verify_password


router = APIRouter()
validation = {422: {"model": ValidationErrorResponse}, 500: {"model": Error}}


@router.post("/auth/register", status_code=201, response_model=Registration,
             tags=["Регистрация и вход"], summary="Создать аккаунт клиента",
             responses={**validation, 409: {"model": Error, "description": "ACCOUNT_EXISTS"}})
def register(body: RegisterRequest, accounts: Annotated[Accounts, Depends(get_accounts)]):
    return accounts.register(body, hash_password(body.password.get_secret_value()))


@router.post("/auth/login", response_model=Token, tags=["Регистрация и вход"],
             summary="Войти и получить Bearer-токен",
             responses={**validation, 401: {"model": Error, "description": "INVALID_CREDENTIALS"}})
def login(body: LoginRequest, accounts: Annotated[Accounts, Depends(get_accounts)],
          tokens: Annotated[Tokens, Depends(get_tokens)]):
    account = accounts.credentials(body.email)
    if not verify_password(body.password.get_secret_value(), account["password_hash"] if account else None):
        raise ApiError(401, "INVALID_CREDENTIALS", headers={"WWW-Authenticate": "Bearer"})
    return Token(access_token=tokens.issue(account["id"]), expires_in=tokens.ttl)


@router.get("/me", response_model=Profile, tags=["Мой профиль"], summary="Открыть свой профиль",
            responses={**validation, 401: {"model": Error, "description": "INVALID_TOKEN"}})
def me(user: Annotated[dict, Depends(current_user)], query: Annotated[NoQuery, Query()]):
    return user


@router.put("/me/driving-license", response_model=Profile, tags=["Мой профиль"],
            summary="Подать или заменить водительское удостоверение",
            responses={**validation, 401: {"model": Error}, 403: {"model": Error},
                       409: {"model": Error}, 422: {"model": ValidationErrorResponse | Error},
                       503: {"model": Error}})
def submit_license(user: Annotated[dict, Depends(document_user)], body: DrivingLicenseRequest,
                   accounts: Annotated[Accounts, Depends(get_accounts)]):
    return accounts.submit_license(user["id"], body)
