from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import Settings
from app.accounts import Accounts
from app.administration import Administration
from app.database import is_ready
from app.errors import install_error_handlers
from app.routers.auth import router
from app.routers.admin import router as admin_router
from app.security import Tokens
from app.rentals import Rentals
from app.routers.rentals import router as rentals_router
from app.reports import Reports
from app.routers.reports import router as reports_router
from app.maintenance import Maintenance
from app.routers.maintenance import router as maintenance_router
from app.catalog import Catalog
from app.routers.catalog import router as catalog_router
from app.promocodes import router as promocodes_router
from app.offers import router as offers_router
from app.vehicles import Vehicles
from app.routers.vehicles import router as vehicles_router


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Unavailable(BaseModel):
    code: Literal["TEMPORARILY_UNAVAILABLE"] = "TEMPORARILY_UNAVAILABLE"


def create_app(settings=None):
    config = settings if settings is not None else Settings.from_env()
    app = FastAPI(title="Каршеринг", version="0.13.0",
                  description="Аккаунты и допуск, каталог, поездки, ТО, платежи и отчёты")
    install_error_handlers(app)
    app.state.accounts = Accounts(config)
    app.state.tokens = Tokens(config)
    app.state.administration = Administration(config)
    app.state.rentals = Rentals(config)
    app.state.reports = Reports(config)
    app.state.maintenance = Maintenance(config)
    app.state.catalog = Catalog(config)
    app.state.vehicles = Vehicles(config)
    app.include_router(router)
    app.include_router(admin_router)
    app.include_router(rentals_router)
    app.include_router(reports_router)
    app.include_router(maintenance_router)
    app.include_router(catalog_router)
    app.include_router(vehicles_router)
    app.include_router(offers_router)
    app.include_router(promocodes_router)

    @app.get("/health", response_model=Health, tags=["Состояние системы"],
             summary="Проверить подключение и версии миграций",
             responses={503: {"model": Unavailable, "description": "БД или схема не готовы"}})
    def health():
        if not is_ready(config):
            return JSONResponse(status_code=503, content=Unavailable().model_dump())
        return Health()

    return app
