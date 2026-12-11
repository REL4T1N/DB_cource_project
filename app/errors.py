"""Public errors contain codes and validation locations, never request values or SQL."""
import json

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import psycopg
from sqlalchemy.exc import DBAPIError, NoResultFound


class ApiError(Exception):
    def __init__(self, status_code, code, *, field=None, headers=None, errors=None):
        self.status_code = status_code
        self.code = code
        self.field = field
        self.headers = headers
        self.errors = errors


def install_error_handlers(app):
    @app.exception_handler(ApiError)
    async def api_error_handler(request, error):
        content = {"code": error.code}
        if error.errors is not None:
            content['errors'] = error.errors
        if error.field is not None and error.code != "FORBIDDEN":
            content["field"] = error.field
        return JSONResponse(status_code=error.status_code, content=content, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request, error):
        errors = [{"loc": list(item["loc"]), "type": item["type"], "msg": item["msg"]}
                  for item in error.errors()]
        return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "errors": errors})

    @app.exception_handler(NoResultFound)
    async def missing_database_row(request, error):
        return JSONResponse(status_code=500, content={"code": "INTERNAL_ERROR"})

    @app.exception_handler(DBAPIError)
    async def orm_database_error(request, error):
        return await database_error_handler(request, error.orig)

    @app.exception_handler(psycopg.Error)
    async def database_error_handler(request, error):
        business_codes = {
            "NOT_FOUND": 404, "DRIVER_NOT_ELIGIBLE": 403,
            "ACTIVE_RENTAL": 409, "LICENSE_ALREADY_USED": 409, "REVIEW_CHANGED": 409,
            "INVALID_LICENSE": 422, "INVALID_REVIEW": 422,
            "TARIFF_NOT_FOUND": 404,
            "OUTSTANDING_DEBT": 409, "VEHICLE_UNAVAILABLE": 409,
            "TARIFF_UNAVAILABLE": 409, "KEY_REUSED": 409,
            "TARIFF_REQUIRED": 422, "REQUEST_KEY_REQUIRED": 422,
            "INVALID_SERVICES": 422, "DUPLICATE_SERVICES": 422, "INVALID_PROMOCODE": 422,
            "ALREADY_CLOSED": 409, "INVALID_ODOMETER": 422, "INVALID_FUEL": 422,
            "FUEL_TOO_LOW": 409, "REASON_REQUIRED": 422,
            "RENTAL_NOT_COMPLETED": 409, "ALREADY_PAID": 409,
            "PROMOCODE_ALREADY_ASSIGNED": 409, "INVALID_RECIPIENT": 422,
            "RESOURCE_EXISTS": 409, "RESOURCE_IN_USE": 409, "HISTORY_CONFLICT": 409,
            "INVALID_REFERENCE": 422, "INVALID_RESOURCE": 422,
        }
        if error.sqlstate == "P0001" and error.diag.message_primary in business_codes:
            code = error.diag.message_primary
            content = {"code": code}
            try:
                field = json.loads(error.diag.message_detail or "{}").get("field")
                if field in {"actor_id", "vehicle_id", "tariff_id", "service_ids", "promo_code",
                             "request_key", "verification_status", "driving_license", "rental_id",
                             "end_km", "end_fuel", "maintenance_id", "reason", "brand_id", "name", "category",
                             "model_id", "license_plate_number", "vin", "manufacture_year"}:
                    content["field"] = field
            except (ValueError, AttributeError):
                pass
            return JSONResponse(status_code=business_codes[code], content=content)
        if error.sqlstate == "P0001" and error.diag.message_primary == "FORBIDDEN":
            return JSONResponse(status_code=403, content={"code": "FORBIDDEN"})
        if error.sqlstate == "P0001" and error.diag.message_primary == "INVALID_QUERY":
            content = {"code": "VALIDATION_ERROR", "errors": [
                {"loc": ["query"], "type": "value_error", "msg": "Invalid query value"}]}
            try:
                field = json.loads(error.diag.message_detail or "{}").get("field")
                if field in {"limit", "offset", "status", "sort", "from", "to", "state", "origin", "vehicle_id"}:
                    content["errors"][0]["loc"].append(field)
            except (ValueError, AttributeError):
                pass
            return JSONResponse(status_code=422, content=content)
        if error.sqlstate == "P0001" and error.diag.message_primary == "ACCOUNT_EXISTS":
            return JSONResponse(status_code=409, content={"code": "ACCOUNT_EXISTS"})
        if error.sqlstate == "P0001" and error.diag.message_primary == "INVALID_ACCOUNT":
            content = {"code": "VALIDATION_ERROR", "errors": [
                {"loc": ["body"], "type": "value_error", "msg": "Invalid account value"}]}
            try:
                field = json.loads(error.diag.message_detail or "{}").get("field")
                if field in {"full_name", "birth_date", "phone", "email", "password"}:
                    content["errors"] = [{"loc": ["body", field], "type": "value_error",
                                          "msg": "Invalid account value"}]
            except (ValueError, AttributeError):
                pass
            return JSONResponse(status_code=422, content=content)
        return JSONResponse(status_code=500, content={"code": "INTERNAL_ERROR"})
