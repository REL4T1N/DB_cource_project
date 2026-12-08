from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request

from app.dependencies import admin_user
from app.maintenance_schemas import (CloseMaintenanceRequest, MaintenanceCard, MaintenanceClosed,
                                     MaintenanceOpened, MaintenanceQuery, OpenMaintenanceRequest)
from app.rental_schemas import Page
from app.schemas import Error, NoQuery, PositiveId, ValidationErrorResponse

router = APIRouter(prefix='/maintenance', tags=['Техническое обслуживание'], responses={
    401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error}, 409: {'model': Error},
    422: {'model': ValidationErrorResponse | Error}, 500: {'model': Error}, 503: {'model': Error}})


def get_maintenance(request: Request):
    return request.app.state.maintenance


Admin = Annotated[dict, Depends(admin_user)]
Store = Annotated[object, Depends(get_maintenance)]
Key = Annotated[UUID, Header(alias='Idempotency-Key', examples=['d46e5205-1100-4111-9000-000000000003'])]


@router.get('', response_model=Page[MaintenanceCard], summary='Открыть список ТО',
            description='Только admin. Без фильтра state выдаются открытые и закрытые заявки; новые первыми.')
def maintenance(user: Admin, store: Store, query: Annotated[MaintenanceQuery, Query()]):
    return store.list(user['id'], query)


@router.get('/{id}', response_model=MaintenanceCard, summary='Открыть карточку ТО')
def card(id: PositiveId, user: Admin, store: Store, query: Annotated[NoQuery, Query()]):
    return store.card(user['id'], id)


@router.post('', status_code=201, response_model=MaintenanceOpened, summary='Открыть плановое ТО',
             description='Только admin. Обязателен UUID Idempotency-Key; повтор возвращает исходное открытие.')
def open_maintenance(user: Admin, store: Store, body: OpenMaintenanceRequest, key: Key):
    return store.open(user['id'], body, key)


@router.post('/{id}/close', response_model=MaintenanceClosed, summary='Закрыть ТО и вернуть машину в выдачу',
             description='Только admin. Обязателен UUID Idempotency-Key; топливо ниже 15% даёт 409 FUEL_TOO_LOW. '
                         'Повтор с прежними показаниями возвращает исходное закрытие.')
def close_maintenance(id: PositiveId, user: Admin, store: Store, body: CloseMaintenanceRequest, key: Key):
    return store.close(user['id'], id, body, key)
