from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import Settings
from app.database import is_ready


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Unavailable(BaseModel):
    code: Literal["TEMPORARILY_UNAVAILABLE"] = "TEMPORARILY_UNAVAILABLE"


def create_app(settings=None):
    config = settings if settings is not None else Settings.from_env()
    app = FastAPI(title="Каршеринг", version="0.1.0", description="TB01: запуск и готовность БД")

    @app.get("/health", response_model=Health, tags=["Состояние системы"],
             summary="Проверить подключение и версии миграций",
             responses={503: {"model": Unavailable, "description": "БД или схема не готовы"}})
    def health():
        if not is_ready(config):
            return JSONResponse(status_code=503, content=Unavailable().model_dump())
        return Health()

    return app
