from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import Settings
from app.accounts import Accounts
from app.database import is_ready
from app.errors import install_error_handlers
from app.routers.auth import router
from app.security import Tokens


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Unavailable(BaseModel):
    code: Literal["TEMPORARILY_UNAVAILABLE"] = "TEMPORARILY_UNAVAILABLE"


def create_app(settings=None):
    config = settings if settings is not None else Settings.from_env()
    app = FastAPI(title="Каршеринг", version="0.2.0",
                  description="Регистрация, вход, профиль и готовность БД")
    install_error_handlers(app)
    app.state.accounts = Accounts(config)
    app.state.tokens = Tokens(config)
    app.include_router(router)

    @app.get("/health", response_model=Health, tags=["Состояние системы"],
             summary="Проверить подключение и версии миграций",
             responses={503: {"model": Unavailable, "description": "БД или схема не готовы"}})
    def health():
        if not is_ready(config):
            return JSONResponse(status_code=503, content=Unavailable().model_dump())
        return Health()

    return app
