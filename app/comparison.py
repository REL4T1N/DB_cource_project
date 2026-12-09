"""Opt-in HTTP comparison; SQL and Python commands share the public contract."""
from typing import Annotated

from fastapi import APIRouter, Depends

from app.database import call_function
from app.rental_schemas import StartRentalRequest, FinishRentalRequest, RentalStart, RentalFinish, PaymentRetry
from app.maintenance_schemas import OpenMaintenanceRequest, CloseMaintenanceRequest, MaintenanceOpened, MaintenanceClosed
from app.schemas import NoQuery, PositiveId
from app.routers import rentals, maintenance
from fastapi import Query


class SqlRentals:
    def __init__(self, settings):
        self.settings = settings

    def start(self, actor_id, body, key):
        result = call_function(self.settings, 'start_rental', (
            actor_id, body.vehicle_id, body.tariff_id, body.service_ids, body.promo_code, key))
        result['vehicle_id'] = result.pop('selected_vehicle_id')
        result['tariff_id'] = result.pop('selected_tariff_id')
        return result

    def finish(self, actor_id, rental_id, body, key):
        result = call_function(self.settings, 'finish_rental', (
            actor_id, rental_id, body.end_km, body.end_fuel, key))
        result['rental_id'] = result.pop('finished_rental_id')
        result['end_km'] = result.pop('final_km')
        result['end_fuel'] = result.pop('final_fuel')
        return result

    def retry_payment(self, actor_id, rental_id, key):
        result = call_function(self.settings, 'retry_payment', (actor_id, rental_id, key))
        result['rental_id'] = result.pop('paid_rental_id')
        return result


class SqlMaintenance:
    def __init__(self, settings):
        self.settings = settings

    def open(self, actor_id, body, key):
        result = call_function(self.settings, 'open_maintenance', (
            actor_id, body.vehicle_id, body.reason, key))
        result['vehicle_id'] = result.pop('selected_vehicle_id')
        result['reason'] = result.pop('saved_reason')
        return result

    def close(self, actor_id, maintenance_id, body, key):
        result = call_function(self.settings, 'close_maintenance', (
            actor_id, maintenance_id, body.end_km, body.end_fuel, key))
        result['maintenance_id'] = result.pop('closed_maintenance_id')
        return result


def comparison_router(version, rental_store, maintenance_store):
    """Delegate to existing HTTP handlers, including their role and input checks."""
    tag = 'Сравнение v0 · SQL' if version == 'v0' else 'Сравнение v1 · Python'
    router = APIRouter(prefix=f'/api/{version}', tags=[tag], responses=rentals.router.responses)

    def get_rentals():
        return rental_store

    def get_maintenance():
        return maintenance_store

    RentalStore = Annotated[object, Depends(get_rentals)]
    MaintenanceStore = Annotated[object, Depends(get_maintenance)]

    @router.post('/rentals', status_code=201, response_model=RentalStart, summary='Начать поездку')
    def start(user: rentals.User, store: RentalStore, body: StartRentalRequest, key: maintenance.Key):
        return rentals.start(user, store, body, key)

    @router.post('/rentals/{id}/finish', response_model=RentalFinish, summary='Вернуть машину')
    def finish(id: PositiveId, user: rentals.User, store: RentalStore,
               body: FinishRentalRequest, key: maintenance.Key):
        return rentals.finish(id, user, store, body, key)

    @router.post('/rentals/{id}/payments', status_code=201, response_model=PaymentRetry,
                 summary='Повторить оплату', description='Без тела запроса. Обязателен UUID Idempotency-Key.')
    def payment(id: PositiveId, user: rentals.User, store: RentalStore, key: maintenance.Key,
                query: Annotated[NoQuery, Query()],
                body: Annotated[None, Depends(rentals.no_payment_body)]):
        return rentals.retry_payment(id, user, store, key, query, body)

    @router.post('/maintenance', status_code=201, response_model=MaintenanceOpened, summary='Открыть ТО')
    def open_job(user: maintenance.Admin, store: MaintenanceStore,
                 body: OpenMaintenanceRequest, key: maintenance.Key):
        return maintenance.open_maintenance(user, store, body, key)

    @router.post('/maintenance/{id}/close', response_model=MaintenanceClosed, summary='Закрыть ТО')
    def close_job(id: PositiveId, user: maintenance.Admin, store: MaintenanceStore,
                  body: CloseMaintenanceRequest, key: maintenance.Key):
        return maintenance.close_maintenance(id, user, store, body, key)

    return router
