from datetime import date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from app.rental_schemas import Money
from app.schemas import Input


class RevenueQuery(Input):
    from_time: AwareDatetime = Field(alias='from', examples=['2026-12-01T00:00:00+03:00'])
    to_time: AwareDatetime = Field(alias='to', examples=['2027-01-01T00:00:00+03:00'])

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
        if self.from_time >= self.to_time:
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
