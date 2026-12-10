# Передача участнику №3

> Исторический документ предыдущей архитектуры. Прежняя SQL-цепочка удалена; её команды не являются инструкцией текущего развёртывания. Актуальны [README](../README.md) и [спецификация SQL baseline](sql_refactoring_spec.md).

> Исторический отчёт. Текущая архитектура, развёртывание и состав функций: [приёмка ORM](orm_cutover.md), [спецификация](orm_refactoring_spec.md). Команды и SQL-функции ниже относятся к прежнему этапу.

Текущий API использует Python для пяти команд аренды, оплаты и ТО. Порядок обновления, распределение функций и конечные права приведены в [приёмке этапа 5](p2_cutover.md). Ниже зафиксирован исходный SQL-контракт этапов 01–04.

Участник №2 передаёт SQL 08–13, тесты функций/триггеров/аудита/конкуренции и
[замеры](performance.md). FastAPI, авторизация HTTP, CRUD и Compose — участник №3.

## Развёртывание

Подключение владельца объектов задаётся через PGHOST, PGPORT, PGDATABASE, PGUSER;
пароль — через защищённый PGPASSFILE/секрет окружения, вне Git. Рекомендуется
отдельный владелец NOLOGIN, не роль API; миграционный пользователь имеет право
создавать роли и выполнять SET ROLE владельца. Схема должна быть доверенной:
право CREATE только у владельца/мигратора.

```sh
# Пример для новой изолированной схемы; имя выбирает оператор.
psql -X -v ON_ERROR_STOP=1 -c 'CREATE SCHEMA carsharing'
export PGOPTIONS='-c search_path=carsharing -c timezone=Europe/Moscow'
python scripts/migrate.py
python scripts/generate_data.py --profile demo --seed 42
psql -X -v ON_ERROR_STOP=1 --single-transaction -f sql/13_roles.sql
```

Порядок мигратора: 01 → 02 → 05 → 07 → 08 → 09 → 10 → 11, затем две
версионированные актуализации 08. Всего 10 записей schema_migrations.
Повторный запуск сохраняет данные. 03 — отдельное наполнение пустой базы,
04 — импорт, 06 — отчёты, 12 — измерения; они не являются миграциями.
13 запускается отдельно **после всех обновлений функций** и повторяем без потери
данных. Он меняет ACL и SECURITY DEFINER пяти функций в выбранной схеме,
не требует пароля и не добавляет запись в schema_migrations. Не выполнять
новый CREATE OR REPLACE функций после 13 без повторного применения 13.

Оператор создаёт отдельный LOGIN без административных атрибутов и без членства
во владельце, выдаёт ему только членство carsharing_api. Например, интерактивно:

```sql
CREATE ROLE carsharing_backend LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
  NOREPLICATION NOBYPASSRLS;
GRANT carsharing_api TO carsharing_backend;
-- В psql: \password carsharing_backend (секрет не попадает в SQL-файл).
ALTER ROLE carsharing_backend IN DATABASE your_database
  SET search_path = pg_catalog, carsharing, pg_temp;
```

Имя БД заменить на фактическое; CONNECT выдать отдельно, если в БД он отозван
у PUBLIC. API подключается как carsharing_backend, никогда как владелец.
Групповая carsharing_api — NOLOGIN. Ей разрешены EXECUTE только пяти операций,
SELECT каталогов brands/models/tariffs/services и трёх представлений.
Нет записи в users (включая role), rentals, vehicles, payments, maintenance,
настройки имитатора, аудит и последовательности; нет EXECUTE вспомогательных
функций. SQL 13 отзывает публичные права в целевой схеме, поэтому применять
в выделенной схеме приложения. Будущие функции текущего владельца также не
получают публичный EXECUTE. CRUD регистрации/проверки прав потребует отдельных
проверяемых функций, а не общего UPDATE users или выдачи владельца API.

Граница доверия: это общая серверная роль, не индивидуальный пользователь БД.
actor_id брать из проверенного токена; не из JSON/заголовка клиента.
Внутри функций проверяются текущая роль client/admin, принадлежность аренды
и состояние под блокировками. Функции не аутентифицируют JWT. Чтение истории
через v_rental_details фильтровать владельцем на сервере; прямые SQL-реквизиты
backend не выдавать клиентам. Требуются параметризованные квалифицированные
вызовы carsharing.start_rental(...), запрет произвольного SQL через HTTP.

## SQL-контракт

Все операции возвращают одну строку; точные типы, снимки, области ключей и
полный справочник ошибок: [business_logic.md](business_logic.md).

| Функция и входные аргументы | Поля строки результата |
|---|---|
| start_rental(bigint actor_id, bigint vehicle_id, bigint tariff_id, bigint[] service_ids, text promo_code, uuid request_key) | rental_id, status, start_time, start_km, start_fuel, selected_vehicle_id, selected_tariff_id, billing_mode, unit_rate, discount_pct, service_snapshots |
| finish_rental(bigint actor_id, bigint rental_id, integer end_km, smallint end_fuel, uuid request_key) | finished_rental_id, status, end_time, final_km, final_fuel, distance_km, price, payment_id, payment_status, debt, vehicle_status, maintenance_id |
| retry_payment(bigint actor_id, bigint rental_id, uuid request_key) | payment_id, paid_rental_id, amount, status, attempted_at, debt |
| open_maintenance(bigint actor_id, bigint vehicle_id, text reason, uuid request_key) | maintenance_id, selected_vehicle_id, origin, saved_reason, opened_at, vehicle_status |
| close_maintenance(bigint actor_id, bigint maintenance_id, integer end_km, smallint end_fuel, uuid request_key) | closed_maintenance_id, vehicle_id, closed_at, close_km, close_fuel, vehicle_status |

Одна READ COMMITTED транзакция на вызов, ответ только после COMMIT. При любой
ошибке ROLLBACK до обработки/повтора. Деньги сериализовать из Decimal,
время — ISO 8601 с зоной. Имена selected_vehicle_id → vehicle_id,
selected_tariff_id → tariff_id, finished_rental_id/paid_rental_id → rental_id,
final_km/final_fuel → end_km/end_fuel, saved_reason → reason,
closed_maintenance_id → maintenance_id. UUID создавать на одну операцию;
повтор того же запроса использует тот же ключ.

| SQLSTATE | Код / ситуация | HTTP |
|---|---|---|
| P0001 | FORBIDDEN, DRIVER_NOT_ELIGIBLE | 403 |
| P0001 | NOT_FOUND, TARIFF_NOT_FOUND | 404 |
| P0001 | ACTIVE_RENTAL, OUTSTANDING_DEBT, VEHICLE_UNAVAILABLE, TARIFF_UNAVAILABLE, KEY_REUSED, ALREADY_CLOSED, FUEL_TOO_LOW, RENTAL_NOT_COMPLETED, ALREADY_PAID | 409 |
| P0001 | TARIFF_REQUIRED, REQUEST_KEY_REQUIRED, INVALID_SERVICES, DUPLICATE_SERVICES, INVALID_PROMOCODE, INVALID_ODOMETER, INVALID_FUEL, REASON_REQUIRED | 422 |
| 40001, 40P01 | Повтор всей транзакции с прежним ключом, ограниченно; исчерпание повторов | 503 |
| 23505 | Только известный ключ идемпотентности/активной аренды: откат и ограниченный повтор; затем бизнес-код. Прочие нарушения — технический дефект | 500 при необработанном дефекте |
| прочие, включая XX000 | Техническая ошибка, без частичного успеха и без раскрытия SQL | 500 |

P0001: код в diag.message_primary, поле в JSON diag.message_detail.
Ошибка типов/UUID/дробного одометра проверяется HTTP-валидатором и даёт 422.
Прямой 42501 означает неверное развёртывание/запрещённый SQL backend, не бизнес-403.

Пример формы успешного HTTP 200 после finish (иллюстрация, ID/время зависят от БД):

```json
{"rental_id":42,"status":"completed","end_time":"2026-12-03T20:00:00+03:00","end_km":70,"end_fuel":14,"distance_km":10,"price":"179.00","payment_id":7,"payment_status":"failed","debt":"179.00","vehicle_status":"maintenance","maintenance_id":3}
```

Отказ имитатора сохраняет аренду и failed, это успешный возврат, не SQL-ошибка.
Пример бизнес-отказа: P0001 / VEHICLE_UNAVAILABLE /
`{"field":"vehicle_id"}` → HTTP 409 `{"code":"VEHICLE_UNAVAILABLE","field":"vehicle_id"}`.
Пример технического отката: тест внедряет XX000 после INSERT payments перед
UPDATE vehicles; HTTP 500 `{"code":"INTERNAL_ERROR"}`, аренда остаётся active,
машина rented с прежними приборами, нет нового платежа/ТО/аудита/finish_key.
Повтор с тем же ключом после устранения сбоя успешен. Проверка:
`python -m pytest -q tests/test_api_role.py::test_api_finish_technical_rollback_and_retry`.

## Имитатор и демонстрация

Только оператор/владелец меняет режим (сохраняется между соединениями):

```sql
BEGIN;
UPDATE carsharing.payment_simulator_config SET decline=true WHERE singleton;
COMMIT;
-- Вернуть успех: decline=false. Уже сохранённые попытки не меняются.
```

Перед защитой выполнить весь pytest, затем показать гонку:
`python -m pytest -q tests/test_start_rental.py::test_two_clients_start_same_vehicle_at_barrier`.
Обе сессии открыты до барьера, один COMMIT, второй VEHICLE_UNAVAILABLE (409),
одна active, одна пара услуг, без платежа/расхода промокода у проигравшего.
В Swagger участник №3 воспроизводит эту же операцию под двумя проверенными
клиентами. Затем победитель возвращает машину с 14%: проверить цену по снимкам,
оплату, выручку только succeeded и одно ТО low_fuel. При decline=true показать
долг и retry после decline=false. Администратор закрывает ТО: 14% → 409,
15% → available. Тестовый SQL-сбой и полный откат показываются отдельно.
