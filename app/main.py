from typing import Literal

from sqlalchemy.pool import NullPool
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
from app.transactions import make_session_factory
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
from app.offer_operations import Offers
from app.promocode_operations import Promocodes
from app.vehicles import Vehicles
from app.routers.vehicles import router as vehicles_router


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Unavailable(BaseModel):
    code: Literal["TEMPORARILY_UNAVAILABLE"] = "TEMPORARILY_UNAVAILABLE"


def create_app(settings=None):
    config = settings if settings is not None else Settings.from_env()
    app = FastAPI(title="Каршеринг", version="0.15.0", description="""
Аккаунты и допуск, каталог, поездки, ТО, платежи и девять отчётов.

Демонстрация (отдельный администратор и два клиента, каждый со своим Authorize):

1. Администратор создаётся оператором: `docker compose exec api python -m scripts.create_admin`.
   Двух клиентов зарегистрируйте через `/auth/register`, войдите через `/auth/login`.
2. До проверки документов старт даёт 403 DRIVER_NOT_ELIGIBLE. Каждый клиент подаёт
   `/me/driving-license`; администратор читает карточку `/admin/verifications/{user_id}`
   и одобряет просмотренную expected_version. Прежние клиентские токены продолжают работать.
3. Администратор создаёт марку, модель категории B и машину через `/admin/*`,
   тариф km со ставкой "10.00". Покажите вторую страницу списка (limit=1, offset=1).
4. Два клиента одновременно вызывают POST `/rentals` для одной машины с разными UUID
   Idempotency-Key: 201 у победителя, 409 VEHICLE_UNAVAILABLE у второго.
5. Оператор включает отказ имитатора (команда в README). Победитель возвращает машину
   через `/rentals/{id}/finish`, увеличив пробег на 10 км, end_fuel=14: completed,
   failed, долг "100.00", одна заявка ТО. Оператор выключает отказ; POST
   `/rentals/{id}/payments` без тела с новым UUID погашает долг.
6. Администратор закрывает `/maintenance/{id}/close`: при 14% — 409 FUEL_TOO_LOW,
   при 15% с новым UUID — 200 и available. Повтор возврата со старым UUID сохраняет чек.
7. Отчёты 1/3/9 не принимают период; 2/4/5/6/7/8 требуют from/to со смещением.
   Отчёт 4 учитывает текущие успешные оплаты. Технический откат после INSERT платежа
   проверяется тестом `test_technical_failure_after_payment_rolls_back_everything_and_same_key_succeeds`.

Idempotency-Key сохраняйте для повтора тех же данных; для новой операции создавайте новый UUID.
Демонстрационные аналитические аккаунты не имеют выданных паролей.
""")
    install_error_handlers(app)
    session_factory = make_session_factory(config, poolclass=NullPool)
    app.state.accounts = Accounts(config, session_factory)
    app.state.tokens = Tokens(config)
    app.state.administration = Administration(config, session_factory)
    app.state.rentals = Rentals(config, session_factory)
    app.state.reports = Reports(config)
    app.state.maintenance = Maintenance(config, session_factory)
    app.state.catalog = Catalog(config, session_factory)
    app.state.vehicles = Vehicles(config, session_factory)
    app.state.offers = Offers(session_factory)
    app.state.promocodes = Promocodes(session_factory)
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
