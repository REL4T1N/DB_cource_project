"""Administrative brands and models, with strict partial updates."""
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.rental_schemas import BodyId
from app.schemas import Input, PageQuery, PositiveId


def catalog_name(value):
    value = value.strip()
    if not value or '\x00' in value:
        raise ValueError('Name must be nonempty and contain no NUL')
    return value


Name = Annotated[str, AfterValidator(catalog_name)]
Category = Annotated[str, Field(pattern=r'^[A-Z][A-Z0-9]*$')]
CatalogSort = Literal['id', '-id', 'name', '-name']


class BrandRequest(Input):
    name: Name = Field(examples=['Lada'])


class ModelRequest(Input):
    brand_id: BodyId = Field(examples=[1])
    name: Name = Field(examples=['Vesta'])
    category: Category = Field(examples=['B'])


class ModelPatch(Input):
    brand_id: BodyId | None = Field(default=None, examples=[1])
    name: Name | None = Field(default=None, examples=['Vesta SW'])
    category: Category | None = Field(default=None, examples=['B'])

    @model_validator(mode='after')
    def nonempty_patch(self):
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError('Provide at least one field; null is not allowed')
        return self


class BrandQuery(PageQuery):
    name: str | None = Field(default=None, pattern=r'^[^\x00]*$')
    sort: CatalogSort = 'id'


class ModelQuery(BrandQuery):
    brand_id: PositiveId | None = None
    category: Category | None = None


class Brand(BaseModel):
    model_config = ConfigDict(json_schema_extra={'examples': [{'id': 1, 'name': 'Lada'}]})
    id: int
    name: str


class Model(Brand):
    model_config = ConfigDict(json_schema_extra={'examples': [
        {'id': 1, 'brand_id': 1, 'name': 'Vesta', 'category': 'B'}]})
    brand_id: int
    category: str
