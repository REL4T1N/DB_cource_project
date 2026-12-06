from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError

from app.dependencies import admin_user
from app.errors import ApiError
from app.report_schemas import (DebtReport, ReportQuery, RevenueReport, AnalyticsReport1, AnalyticsReport2, AnalyticsReport3, AnalyticsReport5, AnalyticsReport6, AnalyticsReport7, AnalyticsReport8)
from app.schemas import Error, PositiveId, ValidationErrorResponse

router = APIRouter(prefix='/reports', tags=['Отчёты'])


def get_reports(request: Request):
    return request.app.state.reports


def report_access(report_id: PositiveId, user: Annotated[dict, Depends(admin_user)]):
    # Check authorization and the supported ID before validating report-specific parameters.
    if report_id not in range(1, 10):
        raise ApiError(404, 'NOT_FOUND')
    return user


@router.get('/{report_id}', response_model=RevenueReport | DebtReport | AnalyticsReport1 | AnalyticsReport2 | AnalyticsReport3 | AnalyticsReport5 | AnalyticsReport6 | AnalyticsReport7 | AnalyticsReport8, summary='Get report 1-9',
            description='Reports 1/3/9: no period. Reports 2/4/5/6/7/8: required from/to with offsets, half-open interval. Only report 2 accepts min_rentals (default 1). Moscow months; current successful payments.',
            responses={401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error},
                       422: {'model': ValidationErrorResponse}, 500: {'model': Error}, 503: {'model': Error}})
def report(report_id: PositiveId, user: Annotated[dict, Depends(report_access)], query: Annotated[ReportQuery, Query()],
           reports: Annotated[object, Depends(get_reports)]):
    errors = []
    for field, alias in (('from_time', 'from'), ('to_time', 'to')):
        if report_id in {2,4,5,6,7,8} and getattr(query, field) is None:
            errors.append({'loc': ('query', alias), 'type': 'missing', 'msg': 'Period boundary required for this report'})
        if report_id in {1,3,9} and field in query.model_fields_set:
            errors.append({'loc': ('query', alias), 'type': 'extra_forbidden', 'msg': 'Period is not allowed for this report'})
    if report_id != 2 and 'min_rentals' in query.model_fields_set:
        errors.append({'loc':('query','min_rentals'),'type':'extra_forbidden','msg':'Only report 2 accepts min_rentals'})
    if errors:
        raise RequestValidationError(errors)
    if report_id == 4: return reports.revenue(user['id'], query)
    if report_id == 9: return reports.debts(user['id'])
    return reports.analytics(user['id'], report_id, query)
