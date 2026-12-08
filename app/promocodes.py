from datetime import datetime
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime, BaseModel, Field, AfterValidator, field_validator, model_validator
from app.catalog_schemas import catalog_name
from app.database import call_function
from app.dependencies import current_user
from app.offers import Admin, Config, Empty, OfferQuery, Rate, errors
from app.rental_schemas import BodyId, Money, Page, TariffQuery
from app.schemas import Input, PositiveId

Code = Annotated[str,AfterValidator(lambda value: catalog_name(value).upper())]
Percent = Annotated[Rate,Field(le=100)]
class PromoRequest(Input):
    code: Code = Field(examples=['WELCOME'])
    percent: Percent = Field(examples=['10.00'])
    valid_from: AwareDatetime = Field(examples=['2026-01-01T00:00:00+03:00'])
    valid_until: AwareDatetime = Field(examples=['2027-01-01T00:00:00+03:00'])
    enabled: bool = True
    @field_validator('valid_from','valid_until',mode='before')
    @classmethod
    def timestamp(cls,value):
        if isinstance(value,str):
            try: return datetime.fromisoformat(value)
            except ValueError: raise ValueError('Use an ISO timestamp with offset') from None
        return value
    @model_validator(mode='after')
    def interval(self):
        if self.valid_until<=self.valid_from: raise ValueError('End must follow start')
        return self
class PromoPatch(Input):
    code: Code | None = None
    percent: Percent | None = None
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    enabled: bool | None = None
    timestamp=field_validator('valid_from','valid_until',mode='before')(PromoRequest.timestamp.__func__)
    @model_validator(mode='after')
    def fields(self):
        if not self.model_fields_set or any(getattr(self,k) is None for k in self.model_fields_set): raise ValueError('Provide non-null fields')
        if self.valid_from and self.valid_until and self.valid_until<=self.valid_from: raise ValueError('End must follow start')
        return self
class AdminQuery(Input):
    limit: int = Field(default=20,ge=1,le=100)
    offset: int = Field(default=0,ge=0,le=2**63-1)
    code: Code | None = None
    enabled: bool | None = None
    sort: Literal['id','-id','code','-code','valid_until','-valid_until']='id'
    boolean=field_validator('enabled',mode='before')(OfferQuery.boolean.__func__)
    @field_validator('limit','offset',mode='before')
    @classmethod
    def integer(cls,value):
        if isinstance(value,str) and value.isascii() and value.isdigit(): return int(value)
        return value
class AssignmentRequest(Input):
    promocode_id: BodyId
class Promo(BaseModel):
    id: int
    code: str
    percent: Money
    valid_from: AwareDatetime
    valid_until: AwareDatetime
    enabled: bool
class AssignedPromo(Promo):
    assigned_at: AwareDatetime
    used_at: AwareDatetime | None
    rental_id: int | None
class Assignment(BaseModel):
    user_id: int
    promocode_id: int
    assigned_at: AwareDatetime
    used_at: AwareDatetime | None
    rental_id: int | None
router=APIRouter(tags=['Promocodes'],responses=errors)
def save(config,user,body,id=None):
    return call_function(config,'save_promocode',(user['id'],id,body.code,body.percent,body.valid_from,body.valid_until,body.enabled))['card']
@router.post('/admin/promocodes',status_code=201,response_model=Promo)
def create(user: Admin,config: Config,body: PromoRequest,query: Empty): return save(config,user,body)
@router.patch('/admin/promocodes/{id}',response_model=Promo)
def patch(id: PositiveId,user: Admin,config: Config,body: PromoPatch,query: Empty): return save(config,user,body,id)
@router.get('/admin/promocodes/{id}',response_model=Promo)
def card(id: PositiveId,user: Admin,config: Config,query: Empty): return call_function(config,'promocode_card',(user['id'],id,False))['card']
@router.delete('/admin/promocodes/{id}',status_code=204)
def delete(id: PositiveId,user: Admin,config: Config,query: Empty):
    call_function(config,'promocode_card',(user['id'],id,True))
    return Response(status_code=204)
@router.post('/admin/users/{id}/promocodes',status_code=201,response_model=Assignment)
def assign(id: PositiveId,user: Admin,config: Config,body: AssignmentRequest,query: Empty): return call_function(config,'assign_promocode',(user['id'],id,body.promocode_id))['card']
def page(config,user,personal,query):
    row=call_function(config,'list_promocodes',(user['id'],personal,getattr(query,'code',None),getattr(query,'enabled',None),query.limit,query.offset,query.sort))
    return {**row,'limit':query.limit,'offset':query.offset}
@router.get('/admin/promocodes',response_model=Page[Promo])
def all_promos(user: Admin,config: Config,query: Annotated[AdminQuery,Query()]): return page(config,user,False,query)
@router.get('/me/promocodes',response_model=Page[AssignedPromo])
def mine(user: Annotated[dict,Depends(current_user)],config: Config,query: Annotated[TariffQuery,Query()]): return page(config,user,True,query)
