from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from app.rental_schemas import Money
from app.schemas import Input


class ReportQuery(Input):
    min_rentals: int | None = Field(default=None, ge=0, le=2**63-1)
    @field_validator('min_rentals', mode='before')
    @classmethod
    def threshold(cls,value):
        if isinstance(value,str) and value.isascii() and value.isdigit(): return int(value)
        return value

    from_time: AwareDatetime | None = Field(default=None, alias='from', examples=['2026-12-01T00:00:00+03:00'])
    to_time: AwareDatetime | None = Field(default=None, alias='to', examples=['2027-01-01T00:00:00+03:00'])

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


class MonthlyRevenue(BaseModel):
    month: date
    revenue: Money


class RevenueReport(BaseModel):
    report_id: Literal[4] = 4
    items: list[MonthlyRevenue]

    model_config = {'json_schema_extra': {'examples': [{
        'report_id': 4, 'items': [{'month': '2026-12-01', 'revenue': '99.90'}]}]}}


class ClientDebt(BaseModel):
    id: int
    full_name: str
    debt: Money


class DebtReport(BaseModel):
    report_id: Literal[9] = 9
    items: list[ClientDebt]

    model_config = {'json_schema_extra': {'examples': [{
        'report_id': 9, 'items': [{'id': 12, 'full_name': 'Анна Петрова', 'debt': '99.90'}]}]}}


class ReportVehicle(BaseModel):
    id: int
    brand: str
    model: str
    license_plate_number: str
    fuel_level: int
    tariffs: list[dict[str, object]]
    @field_validator('tariffs',mode='before')
    @classmethod
    def tariff_money(cls,values):
        return [{**value,'unit_rate':format(value['unit_rate'],'.2f')} for value in values]

class PopularBrand(BaseModel):
    id: int
    name: str
    trips: int

class IdleClient(BaseModel):
    id: int
    full_name: str

class ServiceDemand(BaseModel):
    id: int
    name: str
    orders: int

class RankedVehicle(BaseModel):
    brand_id: int
    id: int
    trips: int
    position: int

class RevenueChange(BaseModel):
    month: date
    revenue: Money
    change: Money | None
    change_pct: Money | None

class Utilization(BaseModel):
    id: int
    observed_hours: Money
    occupied_hours: Money
    utilization_pct: Money
    position: int

class AnalyticsReport1(BaseModel):
    model_config = {'json_schema_extra': {'examples': [{'report_id': 1, 'items': [{'id': 1, 'brand': 'Control', 'model': 'Model', 'license_plate_number': 'CTRL', 'fuel_level': 50, 'tariffs': []}]}]}}
    report_id: Literal[1]
    items: list[ReportVehicle]

class AnalyticsReport2(BaseModel):
    model_config = {'json_schema_extra': {'examples': [{'report_id': 2, 'items': [{'id': 1, 'name': 'Control', 'trips': 3}]}]}}
    report_id: Literal[2]
    items: list[PopularBrand]

class AnalyticsReport3(BaseModel):
    model_config = {'json_schema_extra': {'examples': [{'report_id': 3, 'items': [{'id': 2, 'full_name': 'Second'}]}]}}
    report_id: Literal[3]
    items: list[IdleClient]

class AnalyticsReport5(BaseModel):
    model_config = {'json_schema_extra': {'examples': [{'report_id': 5, 'items': [{'id': 1, 'name': 'Insurance', 'orders': 0}]}]}}
    report_id: Literal[5]
    items: list[ServiceDemand]

class AnalyticsReport6(BaseModel):
    model_config = {'json_schema_extra': {'examples': [{'report_id': 6, 'items': [{'brand_id': 1, 'id': 1, 'trips': 3, 'position': 1}]}]}}
    report_id: Literal[6]
    items: list[RankedVehicle]

class AnalyticsReport7(BaseModel):
    model_config = {'json_schema_extra': {'examples': [{'report_id': 7, 'items': [{'month': '2025-01-01', 'revenue': '500.00', 'change': None, 'change_pct': None}]}]}}
    report_id: Literal[7]
    items: list[RevenueChange]

class AnalyticsReport8(BaseModel):
    model_config = {'json_schema_extra': {'examples': [{'report_id': 8, 'items': [{'id': 1, 'observed_hours': '2160.00', 'occupied_hours': '1.83', 'utilization_pct': '0.08', 'position': 1}]}]}}
    report_id: Literal[8]
    items: list[Utilization]
