"""HTTP contracts for the available catalog and a client's rental history."""
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, Field, PlainSerializer, field_validator, model_validator

from app.schemas import Input, PageQuery, PositiveId

Money = Annotated[Decimal, PlainSerializer(lambda value: format(value, '.2f'), return_type=str)]
BodyId = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
IdSort = Literal['id', '-id']
T = TypeVar('T')


class Page(BaseModel, Generic[T]):
    items: list[T]
    limit: int
    offset: int
    total: int


class Tariff(BaseModel):
    id: int
    name: str
    billing_mode: Literal['minute', 'km']
    unit_rate: Money
    currency: Literal['RUB'] = 'RUB'


class AvailableVehicle(BaseModel):
    id: int
    brand: str
    model: str
    brand_id: int
    model_id: int
    license_plate_number: str
    fuel_type: str
    fuel_level: int
    kilometrage: int
    tariffs: list[Tariff]


class Service(BaseModel):
    id: int
    name: str
    price: Money
    enabled: bool


class TariffQuery(PageQuery):
    sort: IdSort = 'id'


class VehicleQuery(PageQuery):
    brand_id: PositiveId | None = None
    model_id: PositiveId | None = None
    fuel_type: str | None = None
    sort: Literal['id', '-id', 'license_plate_number', '-license_plate_number',
                  'kilometrage', '-kilometrage', 'fuel_level', '-fuel_level'] = 'id'


class ServiceQuery(PageQuery):
    enabled: bool | None = None
    name: str | None = None
    sort: Literal['id', '-id', 'name', '-name', 'price', '-price'] = 'id'

    @field_validator('enabled', mode='before')
    @classmethod
    def boolean_query(cls, value):
        if value in ('true', 'false'):
            return value == 'true'
        return value


class RentalQuery(PageQuery):
    status: Literal['active', 'completed'] | None = None
    vehicle_id: PositiveId | None = None
    user_id: PositiveId | None = None
    from_time: AwareDatetime | None = Field(default=None, alias='from')
    to_time: AwareDatetime | None = Field(default=None, alias='to')
    sort: Literal['id', '-id', 'start_time', '-start_time'] = '-start_time'

    @field_validator('from_time', 'to_time', mode='before')
    @classmethod
    def timestamp(cls, value):
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                raise ValueError('Use an ISO 8601 timestamp with timezone') from None
        return value

    @model_validator(mode='after')
    def interval(self):
        if self.from_time is not None and self.to_time is not None and self.from_time >= self.to_time:
            raise ValueError('from must precede to')
        return self


class StartRentalRequest(Input):
    vehicle_id: BodyId = Field(examples=[1])
    tariff_id: BodyId = Field(examples=[1])
    service_ids: list[BodyId] = Field(default_factory=list, examples=[[1, 2]])
    promo_code: str | None = Field(default=None, examples=[None])

    @field_validator('promo_code')
    @classmethod
    def normalize_code(cls, value):
        if value is not None:
            if '\x00' in value:
                raise ValueError('Code must not contain NUL')
            return value.strip().upper() or None
        return value


class ServiceSnapshot(BaseModel):
    service_id: int
    unit_price: Money


class RentalStart(BaseModel):
    rental_id: int
    status: Literal['active']
    start_time: AwareDatetime
    start_km: int
    start_fuel: int
    vehicle_id: int
    tariff_id: int
    billing_mode: Literal['minute', 'km']
    unit_rate: Money
    discount_pct: Decimal
    service_snapshots: list[ServiceSnapshot]

    model_config = {'json_schema_extra': {'examples': [{
        'rental_id': 42, 'status': 'active', 'start_time': '2026-12-05T12:00:00+03:00',
        'start_km': 100, 'start_fuel': 80, 'vehicle_id': 1, 'tariff_id': 1,
        'billing_mode': 'minute', 'unit_rate': '9.00', 'discount_pct': '0.00',
        'service_snapshots': [{'service_id': 1, 'unit_price': '50.00'}]}]}}


class FinishRentalRequest(Input):
    end_km: int = Field(strict=True, ge=0, le=2**31 - 1, examples=[110])
    end_fuel: int = Field(strict=True, ge=0, le=100, examples=[15])


class RentalFinish(BaseModel):
    rental_id: int
    status: Literal['completed']
    end_time: AwareDatetime
    end_km: int
    end_fuel: int
    distance_km: int
    price: Money
    payment_id: int
    payment_status: Literal['failed', 'succeeded']
    debt: Money
    vehicle_status: Literal['available', 'maintenance']
    maintenance_id: int | None

    model_config = {'json_schema_extra': {'examples': [{
        'rental_id': 42, 'status': 'completed', 'end_time': '2026-12-05T12:10:00+03:00',
        'end_km': 110, 'end_fuel': 15, 'distance_km': 10, 'price': '99.90',
        'payment_id': 7, 'payment_status': 'succeeded', 'debt': '0.00',
        'vehicle_status': 'available', 'maintenance_id': None}]}}


class PaymentRetry(BaseModel):
    payment_id: int
    rental_id: int
    amount: Money
    status: Literal['failed', 'succeeded']
    attempted_at: AwareDatetime
    debt: Money

    model_config = {'json_schema_extra': {'examples': [{
        'payment_id': 8, 'rental_id': 42, 'amount': '99.90', 'status': 'succeeded',
        'attempted_at': '2026-12-05T13:00:00+03:00', 'debt': '0.00'}]}}


class Payment(BaseModel):
    id: int
    amount: Money
    status: Literal['failed', 'succeeded']
    attempted_at: AwareDatetime


class RentalService(BaseModel):
    id: int
    name: str
    price: Money


class RentalCard(BaseModel):
    id: int
    user_id: int
    vehicle_id: int
    tariff_id: int
    full_name: str
    license_plate_number: str
    status: Literal['active', 'completed']
    start_time: AwareDatetime
    end_time: AwareDatetime | None
    start_km: int
    end_km: int | None
    distance_km: int | None
    start_fuel: int
    end_fuel: int | None
    billing_mode: Literal['minute', 'km']
    unit_rate: Money
    discount_pct: Decimal
    price: Money | None
    services: list[RentalService]
    paid: Money
    payment_attempts: int
    payment_history: list[Payment]
    debt: Money


