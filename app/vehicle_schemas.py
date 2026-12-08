"""Fleet input, administrative cards and filters."""
from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.rental_schemas import BodyId, VehicleQuery
from app.schemas import Input


def trimmed_text(value):
    value = value.strip()
    if not value or '\x00' in value:
        raise ValueError('Value must be nonempty and contain no NUL')
    return value


def normalized_identifier(value):
    return trimmed_text(value).upper()


Plate = Annotated[str, AfterValidator(normalized_identifier)]
Vin = Annotated[str, AfterValidator(normalized_identifier), Field(pattern=r'^[A-HJ-NPR-Z0-9]{17}$')]
FuelType = Annotated[str, AfterValidator(trimmed_text)]
Year = Annotated[int, Field(strict=True, ge=1886, le=32767)]
VehicleStatus = Literal['available', 'rented', 'maintenance']


class VehicleRequest(Input):
    model_id: BodyId = Field(examples=[1])
    license_plate_number: Plate = Field(examples=['А123ВС77'])
    vin: Vin = Field(examples=['XTA12345678901234'])
    manufacture_year: Year = Field(examples=[2024])
    fuel_type: FuelType = Field(examples=['petrol'])
    fuel_level: int = Field(strict=True, ge=0, le=100, examples=[15])
    kilometrage: int = Field(strict=True, ge=0, le=2**31 - 1, examples=[100])
    commissioned_at: AwareDatetime = Field(examples=['2026-12-06T12:00:00+03:00'])

    @field_validator('commissioned_at', mode='before')
    @classmethod
    def timestamp(cls, value):
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                raise ValueError('Use an ISO 8601 timestamp with timezone') from None
        return value

    @model_validator(mode='after')
    def year_before_commissioning(self):
        try:
            commissioning_year = self.commissioned_at.astimezone(ZoneInfo('Europe/Moscow')).year
        except (OverflowError, ValueError):
            raise ValueError('Commissioning timestamp is outside the supported range') from None
        if self.manufacture_year > commissioning_year:
            raise ValueError('Manufacture year must not follow commissioning year')
        return self


class VehiclePatch(Input):
    model_id: BodyId | None = None
    license_plate_number: Plate | None = None
    vin: Vin | None = None
    manufacture_year: Year | None = None
    fuel_type: FuelType | None = None

    @model_validator(mode='after')
    def nonempty_patch(self):
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError('Provide at least one field; null is not allowed')
        return self


class FleetQuery(VehicleQuery):
    status: VehicleStatus | None = None
    fuel_type: str | None = Field(default=None, pattern=r'^[^\x00]*$')


class VehicleCard(BaseModel):
    id: int
    model_id: int
    license_plate_number: str
    vin: str
    manufacture_year: int
    fuel_type: str
    fuel_level: int
    kilometrage: int
    status: VehicleStatus
    commissioned_at: AwareDatetime

    model_config = ConfigDict(json_schema_extra={'examples': [{
        'id': 42, 'model_id': 1, 'license_plate_number': 'А123ВС77', 'vin': 'XTA12345678901234',
        'manufacture_year': 2024, 'fuel_type': 'petrol', 'fuel_level': 15, 'kilometrage': 100,
        'status': 'available', 'commissioned_at': '2026-12-06T12:00:00+03:00'}]})
