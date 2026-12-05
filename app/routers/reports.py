from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.dependencies import admin_user
from app.errors import ApiError
from app.report_schemas import RevenueQuery, RevenueReport
from app.schemas import Error, PositiveId, ValidationErrorResponse

router = APIRouter(prefix='/reports', tags=['Отчёты'])


def get_reports(request: Request):
    return request.app.state.reports


def report_access(report_id: PositiveId, user: Annotated[dict, Depends(admin_user)]):
    # Check authorization and the supported ID before validating report-specific parameters.
    if report_id != 4:
        raise ApiError(404, 'NOT_FOUND')
    return user


@router.get('/{report_id}', response_model=RevenueReport, summary='Получить выручку по месяцам',
            description='Пока доступен отчёт 4. from включается, to исключается; обе границы со смещением обязательны. '
                        'Успешные платежи группируются по месяцу Москвы. Остальные ID добавляются в TB08/TB14.',
            responses={401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error},
                       422: {'model': ValidationErrorResponse}, 500: {'model': Error}, 503: {'model': Error}})
def report(user: Annotated[dict, Depends(report_access)], query: Annotated[RevenueQuery, Query()],
           reports: Annotated[object, Depends(get_reports)]):
    return reports.revenue(user['id'], query)
