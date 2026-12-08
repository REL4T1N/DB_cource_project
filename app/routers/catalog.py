from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.catalog import Catalog
from app.catalog_schemas import Brand, BrandQuery, BrandRequest, Model, ModelPatch, ModelQuery, ModelRequest
from app.dependencies import admin_user
from app.rental_schemas import Page
from app.schemas import Error, NoQuery, PositiveId, ValidationErrorResponse


router = APIRouter(prefix='/admin', tags=['Марки и модели'])
errors = {401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error},
          409: {'model': Error}, 422: {'model': ValidationErrorResponse | Error},
          500: {'model': Error}, 503: {'model': Error}}


def get_catalog(request: Request):
    return request.app.state.catalog


Admin = Annotated[dict, Depends(admin_user)]
Database = Annotated[Catalog, Depends(get_catalog)]
EmptyQuery = Annotated[NoQuery, Query()]


@router.post('/brands', status_code=201, response_model=Brand, responses=errors,
             summary='Создать марку')
def create_brand(user: Admin, body: BrandRequest, query: EmptyQuery, catalog: Database):
    return catalog.save_brand(user['id'], body)


@router.get('/brands', response_model=Page[Brand], responses=errors,
            summary='Найти марки', description='Поиск name по буквальной подстроке без учёта регистра.')
def brands(user: Admin, query: Annotated[BrandQuery, Query()], catalog: Database):
    return catalog.page(user['id'], 'brands', query)


@router.get('/brands/{id}', response_model=Brand, responses=errors, summary='Открыть марку')
def brand(id: PositiveId, user: Admin, query: EmptyQuery, catalog: Database):
    return catalog.card(user['id'], 'brands', id)


@router.patch('/brands/{id}', response_model=Brand, responses=errors, summary='Переименовать марку')
def edit_brand(id: PositiveId, user: Admin, body: BrandRequest, query: EmptyQuery, catalog: Database):
    return catalog.save_brand(user['id'], body, id)


@router.delete('/brands/{id}', status_code=204, responses=errors, summary='Удалить неиспользуемую марку')
def delete_brand(id: PositiveId, user: Admin, query: EmptyQuery, catalog: Database):
    catalog.delete(user['id'], 'brands', id)
    return Response(status_code=204)


@router.post('/models', status_code=201, response_model=Model, responses=errors, summary='Создать модель')
def create_model(user: Admin, body: ModelRequest, query: EmptyQuery, catalog: Database):
    return catalog.save_model(user['id'], body)


@router.get('/models', response_model=Page[Model], responses=errors, summary='Найти модели',
            description='Фильтры brand_id, category, name; сортировка id/name и -id/-name, затем ID.')
def models(user: Admin, query: Annotated[ModelQuery, Query()], catalog: Database):
    return catalog.page(user['id'], 'models', query)


@router.get('/models/{id}', response_model=Model, responses=errors, summary='Открыть модель')
def model(id: PositiveId, user: Admin, query: EmptyQuery, catalog: Database):
    return catalog.card(user['id'], 'models', id)


@router.patch('/models/{id}', response_model=Model, responses=errors, summary='Изменить модель',
              description='После первой поездки связанной машины изменение brand_id/category даёт HISTORY_CONFLICT.')
def edit_model(id: PositiveId, user: Admin, body: ModelPatch, query: EmptyQuery, catalog: Database):
    return catalog.save_model(user['id'], body, id)


@router.delete('/models/{id}', status_code=204, responses=errors, summary='Удалить неиспользуемую модель')
def delete_model(id: PositiveId, user: Admin, query: EmptyQuery, catalog: Database):
    catalog.delete(user['id'], 'models', id)
    return Response(status_code=204)
