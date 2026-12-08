from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.exceptions import RequestValidationError

from app.dependencies import current_user
from app.errors import ApiError
from app.rental_schemas import (AvailableVehicle, FinishRentalRequest, Page, PaymentRetry, RentalCard, RentalFinish, RentalQuery, RentalStart,
                                Service, ServiceQuery, StartRentalRequest, Tariff, TariffQuery, VehicleQuery)
from app.schemas import Error, NoQuery, PositiveId, ValidationErrorResponse

router = APIRouter(tags=['Каталог и поездки'], responses={
    401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error},
    409: {'model': Error}, 422: {'model': ValidationErrorResponse | Error},
    500: {'model': Error}, 503: {'model': Error}})


def get_rentals(request: Request):
    return request.app.state.rentals


User = Annotated[dict, Depends(current_user)]
Store = Annotated[object, Depends(get_rentals)]


@router.get('/vehicles/available', response_model=Page[AvailableVehicle], summary='Выбрать доступную машину')
def available(user: User, store: Store, query: Annotated[VehicleQuery, Query()]):
    return store.available(query)


@router.get('/vehicles/{id}/tariffs', response_model=Page[Tariff], summary='Посмотреть тарифы доступной машины')
def tariffs(id: PositiveId, user: User, store: Store, query: Annotated[TariffQuery, Query()]):
    return store.tariffs(user['id'], id, query)


@router.get('/services', response_model=Page[Service], summary='Посмотреть включённые услуги')
def services(user: User, store: Store, query: Annotated[ServiceQuery, Query()]):
    return store.services(query)


@router.post('/rentals', status_code=201, response_model=RentalStart, summary='Начать свою поездку',
             description='UUID Idempotency-Key обязателен. Повтор с тем же ключом и данными возвращает исходный старт.')
def start(user: User, store: Store, body: StartRentalRequest,
          key: Annotated[UUID, Header(alias='Idempotency-Key', examples=['d46e5205-1100-4111-9000-000000000001'])]):
    if user['role'] != 'client':
        raise ApiError(403, 'FORBIDDEN')
    return store.start(user['id'], body, key)


@router.post('/rentals/{id}/finish', response_model=RentalFinish, summary='Вернуть машину и получить чек',
             description='UUID Idempotency-Key обязателен. Отказ оплаты возвращает 200 с долгом. '
                         'Повтор с тем же ключом и показаниями возвращает исходный чек.')
def finish(id: PositiveId, user: User, store: Store, body: FinishRentalRequest,
           key: Annotated[UUID, Header(alias='Idempotency-Key', examples=['d46e5205-1100-4111-9000-000000000002'])]):
    if user['role'] != 'client':
        raise ApiError(403, 'FORBIDDEN')
    return store.finish(user['id'], id, body, key)


async def no_payment_body(request: Request):
    if await request.body():
        raise RequestValidationError([{'loc': ('body',), 'type': 'extra_forbidden',
                                       'msg': 'This operation does not accept a request body'}])


@router.post('/rentals/{id}/payments', status_code=201, response_model=PaymentRetry,
             summary='Погасить долг по своей поездке',
             description='Без тела запроса. Обязателен UUID Idempotency-Key. Отказ оплаты возвращает 201 с failed; '
                         'повтор ключа возвращает исходную попытку, новый ключ после оплаты — 409 ALREADY_PAID.')
def retry_payment(id: PositiveId, user: User, store: Store,
                  key: Annotated[UUID, Header(alias='Idempotency-Key', examples=['d46e5205-1100-4111-9000-000000000004'])],
                  query: Annotated[NoQuery, Query()], body: Annotated[None, Depends(no_payment_body)]):
    if user['role'] != 'client':
        raise ApiError(403, 'FORBIDDEN')
    return store.retry_payment(user['id'], id, key)


@router.get('/rentals', response_model=Page[RentalCard], summary='Открыть историю поездок')
def history(user: User, store: Store, query: Annotated[RentalQuery, Query()]):
    if user['role'] != 'admin' and query.user_id is not None:
        raise RequestValidationError([{'loc': ('query', 'user_id'), 'type': 'extra_forbidden',
                                       'msg': 'This filter is available to administrators only'}])
    return store.history(user, query)


@router.get('/rentals/{id}', response_model=RentalCard, summary='Открыть карточку поездки')
def card(id: PositiveId, user: User, store: Store, query: Annotated[NoQuery, Query()]):
    return store.card(user, id)
