from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.dependencies import admin_user
from app.rental_schemas import Page
from app.schemas import Error, NoQuery, PositiveId, ValidationErrorResponse
from app.vehicle_schemas import FleetQuery, VehicleCard, VehiclePatch, VehicleRequest
from app.vehicles import Vehicles


router = APIRouter(prefix='/admin/vehicles', tags=['Автопарк'])
errors = {401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error},
          409: {'model': Error}, 422: {'model': ValidationErrorResponse | Error},
          500: {'model': Error}, 503: {'model': Error}}


def get_vehicles(request: Request):
    return request.app.state.vehicles


Admin = Annotated[dict, Depends(admin_user)]
Database = Annotated[Vehicles, Depends(get_vehicles)]
EmptyQuery = Annotated[NoQuery, Query()]


@router.post('', status_code=201, response_model=VehicleCard, responses=errors,
             summary='Ввести машину в парк',
             description='При топливе 0–14% атомарно создаются машина в maintenance и авто-ТО low_fuel. '
                         'При 15–100% статус available. Статус задаётся сервером.')
def create_vehicle(user: Admin, body: VehicleRequest, query: EmptyQuery, vehicles: Database):
    return vehicles.create(user['id'], body)


@router.get('', response_model=Page[VehicleCard], responses=errors, summary='Найти машины в парке',
            description='Фильтры brand_id, model_id, status, fuel_type; сортировка по id, '
                        'license_plate_number, kilometrage, fuel_level и в обратном порядке. При равенстве — ID.')
def fleet(user: Admin, query: Annotated[FleetQuery, Query()], vehicles: Database):
    return vehicles.page(user['id'], query)


@router.get('/{id}', response_model=VehicleCard, responses=errors, summary='Открыть карточку машины')
def vehicle(id: PositiveId, user: Admin, query: EmptyQuery, vehicles: Database):
    return vehicles.card(user['id'], id)


@router.patch('/{id}', response_model=VehicleCard, responses=errors, summary='Изменить карточку машины',
              description='Смена model_id разрешена до первой поездки. Статус, приборы и commissioned_at '
                          'не принимаются; показания меняются при возврате или закрытии ТО.')
def edit_vehicle(id: PositiveId, user: Admin, body: VehiclePatch, query: EmptyQuery, vehicles: Database):
    return vehicles.patch(user['id'], id, body)


@router.delete('/{id}', status_code=204, responses=errors, summary='Удалить неиспользуемую машину',
               description='При наличии поездок или ТО возвращается 409 RESOURCE_IN_USE.')
def delete_vehicle(id: PositiveId, user: Admin, query: EmptyQuery, vehicles: Database):
    vehicles.delete(user['id'], id)
    return Response(status_code=204)
