from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.administration import Administration
from app.dependencies import admin_user, get_administration
from app.schemas import Error, ValidationErrorResponse, VerificationPage, VerificationQuery


router = APIRouter(prefix="/admin", tags=["Администрирование"])


@router.get("/verifications", response_model=VerificationPage, summary="Открыть очередь проверки документов",
            description="Только клиенты с поданным удостоверением; по умолчанию pending и порядок подачи, затем ID.",
            responses={401: {"model": Error}, 403: {"model": Error},
                       422: {"model": ValidationErrorResponse}, 500: {"model": Error}})
def verifications(user: Annotated[dict, Depends(admin_user)],
                  query: Annotated[VerificationQuery, Query()],
                  administration: Annotated[Administration, Depends(get_administration)]):
    return administration.verifications(user["id"], query)
