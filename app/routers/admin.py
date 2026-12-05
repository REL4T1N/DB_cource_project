from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.administration import Administration
from app.dependencies import admin_user, get_administration
from app.schemas import (BlockClientRequest, ClientAccessState, Error, NoQuery, PositiveId,
                         UnblockClientRequest, ValidationErrorResponse, VerificationCard,
                         VerificationDecision, VerificationDecisionRequest, VerificationPage, VerificationQuery)


router = APIRouter(prefix="/admin", tags=["Администрирование"])


@router.get("/verifications", response_model=VerificationPage, summary="Открыть очередь проверки документов",
            description="Только клиенты с поданным удостоверением; по умолчанию pending и порядок подачи, затем ID.",
            responses={401: {"model": Error}, 403: {"model": Error},
                       422: {"model": ValidationErrorResponse}, 500: {"model": Error}})
def verifications(user: Annotated[dict, Depends(admin_user)],
                  query: Annotated[VerificationQuery, Query()],
                  administration: Annotated[Administration, Depends(get_administration)]):
    return administration.verifications(user["id"], query)


@router.get("/verifications/{user_id}", response_model=VerificationCard,
            summary="Открыть карточку поданной заявки",
            responses={401: {"model": Error}, 403: {"model": Error}, 404: {"model": Error},
                       422: {"model": ValidationErrorResponse}, 500: {"model": Error}})
def verification_card(user: Annotated[dict, Depends(admin_user)], user_id: PositiveId,
                      query: Annotated[NoQuery, Query()],
                      administration: Annotated[Administration, Depends(get_administration)]):
    return administration.verification_card(user["id"], user_id)


@router.post("/verifications/{user_id}/decision", response_model=VerificationDecision,
             summary="Одобрить или отклонить текущую версию заявки",
             responses={401: {"model": Error}, 403: {"model": Error}, 404: {"model": Error},
                        409: {"model": Error}, 422: {"model": ValidationErrorResponse | Error},
                        500: {"model": Error}, 503: {"model": Error}})
def decide_verification(user: Annotated[dict, Depends(admin_user)], user_id: PositiveId,
                        body: VerificationDecisionRequest,
                        administration: Annotated[Administration, Depends(get_administration)]):
    return administration.decide(user["id"], user_id, body)


@router.post('/users/{id}/block', response_model=ClientAccessState,
             summary='Заблокировать клиента с указанием причины',
             description='Только admin. expected_version берётся из актуального профиля/карточки. '
                         'Блокировка разрешена из pending, verified и rejected; активная поездка сохраняется.',
             responses={401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error},
                        409: {'model': Error}, 422: {'model': ValidationErrorResponse | Error},
                        500: {'model': Error}, 503: {'model': Error}})
def block_client(id: PositiveId, user: Annotated[dict, Depends(admin_user)], body: BlockClientRequest,
                 query: Annotated[NoQuery, Query()],
                 administration: Annotated[Administration, Depends(get_administration)]):
    return administration.set_block(user['id'], id, body, blocked=True)


@router.post('/users/{id}/unblock', response_model=ClientAccessState,
             summary='Разблокировать клиента и направить на повторную проверку',
             description='Только admin. Только из blocked с актуальной expected_version. '
                         'При наличии прав клиент возвращается в очередь pending, без прав ожидает их подачи.',
             responses={401: {'model': Error}, 403: {'model': Error}, 404: {'model': Error},
                        409: {'model': Error}, 422: {'model': ValidationErrorResponse | Error},
                        500: {'model': Error}, 503: {'model': Error}})
def unblock_client(id: PositiveId, user: Annotated[dict, Depends(admin_user)], body: UnblockClientRequest,
                   query: Annotated[NoQuery, Query()],
                   administration: Annotated[Administration, Depends(get_administration)]):
    return administration.set_block(user['id'], id, body, blocked=False)
