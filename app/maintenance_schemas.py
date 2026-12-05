from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from app.rental_schemas import BodyId
from app.schemas import Input, PageQuery, PositiveId


class MaintenanceQuery(PageQuery):
    state: Literal['open', 'closed'] | None = None
    vehicle_id: PositiveId | None = None
    origin: Literal['manual', 'auto_low_fuel'] | None = None
    sort: Literal['id', '-id', 'opened_at', '-opened_at'] = '-opened_at'


class OpenMaintenanceRequest(Input):
    vehicle_id: BodyId = Field(examples=[1])
    reason: str = Field(examples=['Плановый осмотр'])

    @field_validator('reason')
    @classmethod
    def normalized_reason(cls, value):
        value = value.strip()
        if not value or '\x00' in value:
            raise ValueError('Reason must not be empty or contain NUL')
        return value


class CloseMaintenanceRequest(Input):
    end_km: int = Field(strict=True, ge=0, le=2**31 - 1, examples=[110])
    end_fuel: int = Field(strict=True, ge=0, le=100, examples=[15])


class MaintenanceOpened(BaseModel):
    maintenance_id: int
    vehicle_id: int
    origin: Literal['manual']
    reason: str
    opened_at: AwareDatetime
    vehicle_status: Literal['maintenance']

    model_config = {'json_schema_extra': {'examples': [{
        'maintenance_id': 3, 'vehicle_id': 1, 'origin': 'manual', 'reason': 'Плановый осмотр',
        'opened_at': '2026-12-05T12:00:00+03:00', 'vehicle_status': 'maintenance'}]}}


class MaintenanceClosed(BaseModel):
    maintenance_id: int
    vehicle_id: int
    closed_at: AwareDatetime
    close_km: int
    close_fuel: int
    vehicle_status: Literal['available']

    model_config = {'json_schema_extra': {'examples': [{
        'maintenance_id': 3, 'vehicle_id': 1, 'closed_at': '2026-12-05T13:00:00+03:00',
        'close_km': 110, 'close_fuel': 15, 'vehicle_status': 'available'}]}}


class MaintenanceCard(BaseModel):
    id: int
    vehicle_id: int
    license_plate_number: str
    vehicle_status: Literal['available', 'rented', 'maintenance']
    kilometrage: int
    fuel_level: int
    state: Literal['open', 'closed']
    origin: Literal['manual', 'auto_low_fuel']
    reason: str
    source_rental_id: int | None
    opened_by: int | None
    closed_by: int | None
    opened_at: AwareDatetime
    closed_at: AwareDatetime | None
    close_km: int | None
    close_fuel: int | None
