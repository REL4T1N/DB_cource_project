from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError

from app.dependencies import admin_user
from app.errors import ApiError
from app.report_schemas import DebtReport, ReportQuery, RevenueReport
from app.schemas import Error, PositiveId, ValidationErrorResponse

router = APIRouter(prefix='/reports', tags=['Отчёты'])


def get_reports(request: Request):
    return request.app.state.reports


def report_access(report_id: PositiveId, user: Annotated[dict, Depends(admin_user)]):
    # Check authorization and the supported ID before validating report-specific parameters.
    if report_id not in {4, 9}:
        raise ApiError(404, 'NOT_FOUND')
    return user


@router.get('/{report_id}', response_model=RevenueReport | DebtReport, summary='Получить выручку или текущие долги',
            description='Отчёт 4: from включается, to исключается; обе границы со смещением обязательны, месяцы Москвы. '
                        'Отчёт 9: текущие положительные долги, параметры периода запрещены. Остальные ID добавляются в TB14.',
            responses={401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error},
                       422: {'model': ValidationErrorResponse}, 500: {'model': Error}, 503: {'model': Error}})
def report(report_id: PositiveId, user: Annotated[dict, Depends(report_access)], query: Annotated[ReportQuery, Query()],
           reports: Annotated[object, Depends(get_reports)]):
    errors = []
    for field, alias in (('from_time', 'from'), ('to_time', 'to')):
        if report_id == 4 and getattr(query, field) is None:
            errors.append({'loc': ('query', alias), 'type': 'missing', 'msg': 'Field required for report 4'})
        if report_id == 9 and field in query.model_fields_set:
            errors.append({'loc': ('query', alias), 'type': 'extra_forbidden', 'msg': 'Period is not allowed for report 9'})
    if errors:
        raise RequestValidationError(errors)
    return reports.revenue(user['id'], query) if report_id == 4 else reports.debts(user['id'])
