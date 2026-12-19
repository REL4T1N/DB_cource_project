from contextlib import contextmanager
import time

import psycopg
from sqlalchemy import create_engine, text
from sqlalchemy.pool import QueuePool
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import DBAPIError

from app.config import schema_name
from app.orm import SCHEMA
from app.database import FUNCTION_CONFLICTS
from app.errors import ApiError


def make_session_factory(settings, *, poolclass=QueuePool):
    """Один движок на приложение; HTTP-фабрика использует NullPool для соединений отдельных операций."""
    schema_name(settings.schema)
    engine = create_engine(
        'postgresql+psycopg://',
        creator=lambda: psycopg.connect(**settings.connection_kwargs()),
        poolclass=poolclass, isolation_level='READ COMMITTED', hide_parameters=True,
        execution_options={'schema_translate_map': {SCHEMA: settings.schema}},
    )
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def anonymous_operation(session_factory):
    """Транзакция операции без автора (регистрации или админский путь)."""
    with session_factory.begin() as session:
        session.execute(text("SELECT set_config('app.actor_id', '', true)"))
        yield session


def run_anonymous_operation(session_factory, service, *args):
    """Повторяет только отменённые транзакции."""
    for attempt in range(3):
        try:
            with anonymous_operation(session_factory) as session:
                result = service(session, *args)
            return result
        except DBAPIError as error:
            if getattr(error.orig, 'sqlstate', None) not in {'40001', '40P01'}:
                raise
            if attempt == 2:
                raise ApiError(503, 'TEMPORARILY_UNAVAILABLE') from None
            time.sleep(0.025 * (attempt + 1))


@contextmanager
def operation(session_factory, actor_id):
    """Выдаёт одну Session, фиксирует при выходе и откатывает при любой ошибке.

    actor_id берётся из проверенной аутентификации. Сервис не должен фиксировать
    или откатывать транзакцию, начинать другую либо возвращать/сериализовать ответ
    внутри блока. Внутри формируется результат, наружу он передаётся после успешного
    выхода. Повторы выполняются для всей операции с исходным ключом идемпотентности.
    """
    if type(actor_id) is not int or not 0 < actor_id <= 9223372036854775807:
        raise ValueError('actor_id must be a positive bigint')
    with session_factory.begin() as session:
        session.execute(text("SELECT set_config('app.actor_id', :actor, true)"),
                        {'actor': str(actor_id)})
        yield session


def run_operation(session_factory, actor_id, name, service, *args):
    """Фиксирует до возврата; повторяет известные конфликты целиком в новых транзакциях."""
    for attempt in range(3):
        try:
            with operation(session_factory, actor_id) as session:
                result = service(session, actor_id, *args)
            return result
        except DBAPIError as error:
            state = getattr(error.orig, 'sqlstate', None)
            constraint = getattr(getattr(error.orig, 'diag', None), 'constraint_name', None)
            conflict = FUNCTION_CONFLICTS.get(name, {}).get(constraint) if state == '23505' else None
            if conflict is None and state not in {'40001', '40P01'}:
                raise
            if attempt == 2:
                if conflict is not None:
                    raise ApiError(409, conflict, field='request_key') from None
                raise ApiError(503, 'TEMPORARILY_UNAVAILABLE') from None
            time.sleep(0.025 * (attempt + 1))
