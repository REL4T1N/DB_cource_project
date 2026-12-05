"""Public errors contain codes and validation locations, never request values or SQL."""
import json

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import psycopg


class ApiError(Exception):
    def __init__(self, status_code, code, *, field=None, headers=None):
        self.status_code = status_code
        self.code = code
        self.field = field
        self.headers = headers


def install_error_handlers(app):
    @app.exception_handler(ApiError)
    async def api_error_handler(request, error):
        content = {"code": error.code}
        if error.field is not None:
            content["field"] = error.field
        return JSONResponse(status_code=error.status_code, content=content, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request, error):
        errors = [{"loc": list(item["loc"]), "type": item["type"], "msg": item["msg"]}
                  for item in error.errors()]
        return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "errors": errors})

    @app.exception_handler(psycopg.Error)
    async def database_error_handler(request, error):
        if error.sqlstate == "P0001" and error.diag.message_primary == "FORBIDDEN":
            return JSONResponse(status_code=403, content={"code": "FORBIDDEN"})
        if error.sqlstate == "P0001" and error.diag.message_primary == "INVALID_QUERY":
            content = {"code": "VALIDATION_ERROR", "errors": [
                {"loc": ["query"], "type": "value_error", "msg": "Invalid query value"}]}
            try:
                field = json.loads(error.diag.message_detail or "{}").get("field")
                if field in {"limit", "offset", "status", "sort"}:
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
