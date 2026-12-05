from decimal import Decimal
from typing import Annotated, Literal
import re
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BeforeValidator, Field, model_validator, field_validator
from psycopg.types.json import Jsonb
from app.catalog_schemas import Name
from app.database import call_function
from app.dependencies import admin_user
from app.rental_schemas import Money, Page, Service, Tariff
from app.schemas import Input, PageQuery, PositiveId, NoQuery, Error, ValidationErrorResponse


def money_input(value):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2})?',value):
        raise ValueError('Use a decimal string with at most two fractional digits')
    return Decimal(value)

Amount = Annotated[Decimal, BeforeValidator(money_input), Field(ge=0,le=Decimal('999999999999.99'))]
Rate = Annotated[Amount, Field(gt=0)]

class ServiceRequest(Input):
    name: Name = Field(examples=['Insurance'])
    price: Amount = Field(examples=['50.00'])
    enabled: bool = True

class TariffRequest(Input):
    name: Name = Field(examples=['Minute'])
    billing_mode: Literal['minute','km']
    unit_rate: Rate = Field(examples=['9.99'])
    enabled: bool = True

class ServicePatch(Input):
    name: Name | None = None
    price: Amount | None = None
    enabled: bool | None = None
    @model_validator(mode='after')
    def patch_fields(self):
        if not self.model_fields_set or any(getattr(self,k) is None for k in self.model_fields_set):
            raise ValueError('Provide at least one field; null is forbidden')
        return self

class TariffPatch(Input):
    name: Name | None = None
    billing_mode: Literal['minute','km'] | None = None
    unit_rate: Rate | None = None
    enabled: bool | None = None
    @model_validator(mode='after')
    def patch_fields(self):
        if not self.model_fields_set or any(getattr(self,k) is None for k in self.model_fields_set):
            raise ValueError('Provide at least one field; null is forbidden')
        return self

class OfferQuery(PageQuery):
    name: str | None = Field(default=None,pattern=r'^[^\x00]*$')
    enabled: bool | None = None
    @field_validator('enabled',mode='before')
    @classmethod
    def boolean(cls,value):
        return {'true':True,'false':False}.get(value,value)

class ServiceQuery(OfferQuery):
    sort: Literal['id','-id','name','-name','price','-price'] = 'id'

class TariffQuery(OfferQuery):
    sort: Literal['id','-id','name','-name','unit_rate','-unit_rate'] = 'id'

class AdminTariff(Tariff):
    enabled: bool

router = APIRouter(prefix='/admin',tags=['Tariffs and services'])
def settings(request: Request):
    return request.app.state.accounts.settings
Admin = Annotated[dict,Depends(admin_user)]
Config = Annotated[object,Depends(settings)]
Empty = Annotated[NoQuery,Query()]
errors={code:{'model':Error} for code in (401,403,404,409,500,503)}
errors[422]={'model':ValidationErrorResponse | Error}

def operation(config,user,collection,action,entry_id=None,body=None):
    payload = body.model_dump(mode='json',exclude_unset=True) if body else None
    return call_function(config,'offer_operation',(user['id'],collection,action,entry_id,Jsonb(payload)))['card']

def page(config,user,collection,query):
    row=call_function(config,'list_offers',(user['id'],collection,query.name,query.enabled,query.limit,query.offset,query.sort))
    return {**row,'limit':query.limit,'offset':query.offset}

@router.post('/tariffs',status_code=201,response_model=AdminTariff,responses=errors)
def create_tariff(user: Admin,config: Config,body: TariffRequest,query: Empty):
    return operation(config,user,'tariffs','save',body=body)

@router.get('/tariffs',response_model=Page[AdminTariff],responses=errors)
def list_tariffs(user: Admin,config: Config,query: Annotated[TariffQuery,Query()]):
    return page(config,user,'tariffs',query)

@router.get('/tariffs/{id}',response_model=AdminTariff,responses=errors)
def get_tariff(id: PositiveId,user: Admin,config: Config,query: Empty):
    return operation(config,user,'tariffs','get',id)

@router.patch('/tariffs/{id}',response_model=AdminTariff,responses=errors)
def patch_tariff(id: PositiveId,user: Admin,config: Config,body: TariffPatch,query: Empty):
    return operation(config,user,'tariffs','save',id,body)

@router.delete('/tariffs/{id}',status_code=204,responses=errors)
def delete_tariff(id: PositiveId,user: Admin,config: Config,query: Empty):
    operation(config,user,'tariffs','delete',id)
    return Response(status_code=204)

@router.post('/services',status_code=201,response_model=Service,responses=errors)
def create_service(user: Admin,config: Config,body: ServiceRequest,query: Empty):
    return operation(config,user,'services','save',body=body)

@router.get('/services',response_model=Page[Service],responses=errors)
def list_services(user: Admin,config: Config,query: Annotated[ServiceQuery,Query()]):
    return page(config,user,'services',query)

@router.get('/services/{id}',response_model=Service,responses=errors)
def get_service(id: PositiveId,user: Admin,config: Config,query: Empty):
    return operation(config,user,'services','get',id)

@router.patch('/services/{id}',response_model=Service,responses=errors)
def patch_service(id: PositiveId,user: Admin,config: Config,body: ServicePatch,query: Empty):
    return operation(config,user,'services','save',id,body)

@router.delete('/services/{id}',status_code=204,responses=errors)
def delete_service(id: PositiveId,user: Admin,config: Config,query: Empty):
    operation(config,user,'services','delete',id)
    return Response(status_code=204)
