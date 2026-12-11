# Основа серверной логики: контракт передачи

> Исторический документ предыдущей архитектуры. Прежняя SQL-цепочка удалена; её команды не являются инструкцией текущего развёртывания. Актуальны [README](../README.md) и [спецификация SQL baseline](sql_refactoring_spec.md).

> Исторический отчёт. Текущая архитектура, развёртывание и состав функций: [приёмка ORM](orm_cutover.md), [спецификация](orm_refactoring_spec.md). Команды и SQL-функции ниже относятся к прежнему этапу.

Реализованы этапы 03–04: расчёт, start_rental, finish_rental, retry_payment,
open_maintenance, close_maintenance, триггеры, аудит, права и индексы.
Развёртывание роли и интеграция API описаны в [передаче участнику №3](handoff_participant_3.md);
результаты оптимизации — в [performance.md](performance.md). FastAPI — следующий этап.

## Расчёт

`calculate_price(elapsed_seconds numeric, distance_km integer, billing_mode text,
unit_rate numeric, discount_pct numeric, services_total numeric) RETURNS numeric`
— IMMUTABLE, PARALLEL SAFE, без чтения таблиц. Все аргументы обязательны.
Длительность, пробег и услуги неотрицательны, ставка строго положительна,
скидка в [0,100], режим ровно minute или km. Числовые NaN и бесконечности
запрещены. Ошибки аргументов имеют SQLSTATE 22023 и имя аргумента в сообщении.

Для minute единицы равны max(1, ceil(elapsed_seconds/60)); для km — distance_km,
включая 0. Итог: round(единицы * unit_rate * (1-discount_pct/100) + services_total, 2).
Промежуточных округлений нет. Возвращается numeric без ограничения разрядности;
при сохранении действует существующий домен money_rub. Передавать снимки условий
из rentals, сумму сохранённых rental_services.unit_price и время по часам БД.

## Бизнес-триггеры

- vehicles_odometer_monotonic: BEFORE UPDATE, запрещает NEW.kilometrage < OLD.kilometrage.
  Равное показание допустимо. NULL и отрицательные исходные значения по-прежнему
  проверяют NOT NULL и CHECK схемы.
- rentals_completed_immutable: BEFORE UPDATE OR DELETE, запрещает любое изменение
  строки с OLD.status=completed, включая UPDATE без изменения значений.
  Вставка completed разрешена для генератора; переход active → completed разрешён
  и проверяется существующим CHECK. Повтор завершения должен читать сохранённый
  результат без UPDATE. Оплата долга добавляет payments, не меняет rentals.

Оба запрета возвращают SQLSTATE 23514 с отдельными сообщениями. CHECK аренды
сравнивает её start_km/end_km; он не заменяет проверку текущего одометра машины.
Противоречий формул со схемой нет. Минимальное совместимое решение для истории —
не проверять INSERT completed против текущего одометра и не пересчитывать историю.

## Аудит и actor_id

Отдельные AFTER ROW триггеры rentals_audit и vehicles_audit записывают INSERT,
UPDATE, DELETE в audit_log(id, entity, entity_id, action, actor_id, changed_at,
old_row, new_row). changed_at берётся через clock_timestamp(). Для INSERT old_row
равен SQL NULL, для DELETE new_row равен SQL NULL. Ошибка и откат транзакции
откатывают также журнал. История до установки триггеров задним числом не пишется.
actor_id nullable и без FK, чтобы журнал не зависел от удаления автора.

OLD/NEW — JSONB с явным разрешённым списком столбцов rentals/vehicles.
start_payload и finish_payload исключены целиком: это произвольный JSON, в нём
нельзя гарантировать отсутствие пароля или полного номера прав. Данные users
и driving_licenses не читаются. Новые поля не попадут в журнал автоматически.
Этот файл пока не журналирует допуск и документы: их аудит — отдельная работа.

Каждая транзакционная функция после проверки actor_id и полномочий, до первого
изменения, устанавливает контекст параметризованным вызовом:

```sql
SELECT set_config('app.actor_id', actor_id::text, true);
```

Третий аргумент true означает LOCAL: контекст исчезает после COMMIT/ROLLBACK и
не переносится на следующий запрос пула. Функция должна **всегда** задавать его,
а не доверять ранее установленному значению. Если в одной транзакции вызываются
несколько операций, каждая заново устанавливает автора; при вложенных операциях
с разными авторами вызывающая функция сохраняет прежний current_setting и
восстанавливает его через set_config(..., true) до следующей записи.
Запрещено использовать session-level SET/set_config(..., false) для автора.
Отсутствующее или пустое значение даёт NULL (миграция, генератор, служебный импорт).
Непустое значение должно приводиться к положительному bigint, иначе ошибка 22023.

**Граница доверия:** пользовательский GUC сам по себе не подтверждает личность:
владелец прямого SQL-доступа может его установить. API берёт actor_id только из
проверенного токена, функция проверяет пользователя и полномочия в БД. SQL 13
запрещает API прямые изменения защищённых таблиц и audit_log, выдаёт EXECUTE
только пяти проверяющим функциям операций. Их SECURITY DEFINER имеет
фиксированный search_path (pg_catalog, доверенная схема, pg_temp); владелец
операций записывает журнал. Текущий audit trigger работает с правами вызывающего и не повышает их;
таблица назначения явно выбирается в схеме исходной таблицы независимо от
search_path вызывающего. Владелец БД остаётся доверенным оператором и может изменять журнал.

## Миграции и проверка

Обычный мигратор применяет 01, 02, 05, 07, 08, 09, 10, 11 одной транзакцией под
advisory-блокировкой и пропускает записанные версии. Обновления 08 имеют две
отдельные версии start_rental_v1 и finish_payment_maintenance_v1. Всего 10 записей.
Таблицы и история не пересоздаются. После мигратора отдельно применить 13 в
транзакции владельца; наполнение, импорт, аналитика и замеры запускаются отдельно.
Тестовая фикстура использует тот же MIGRATIONS, что и мигратор.

`python -m pytest -q tests` проверяет формулы, ввод, запреты, аудит, откаты,
отсутствие переноса LOCAL-контекста, обновление заполненной схемы и повтор миграции.
Тест генератора дополнительно проверяет вставку 1000 исторических completed.

Проверка основы до start_rental: PostgreSQL 18.7, pytest 9.2.0, изолированный кластер
в `/tmp/carsharing-test-pg`, без подключения к демонстрационным базам:

```sh
PGHOST=/tmp PGPORT=55439 PGDATABASE=postgres /tmp/carsharing-test-venv/bin/python -m pytest -q tests
git diff --check
```

Результат: 75 passed; diff --check без замечаний. PostgreSQL 16, указанный как
целевая версия проекта, в этом окружении не проверен.


## start_rental: контракт для участника 3

```sql
start_rental(actor_id bigint, vehicle_id bigint, tariff_id bigint,
             service_ids bigint[], promo_code text, request_key uuid)
RETURNS TABLE (
    rental_id bigint, status text, start_time timestamptz, start_km integer,
    start_fuel smallint, selected_vehicle_id bigint, selected_tariff_id bigint,
    billing_mode text, unit_rate numeric, discount_pct numeric,
    service_snapshots jsonb
)
```

Возвращает ровно одну строку. Вызов: `SELECT * FROM start_rental(%s,%s,%s,%s,%s,%s)`.
Параметры передавать через psycopg, actor_id брать из проверенного токена.
FastAPI строит ответ 201 после COMMIT. В JSON API переименовать
selected_vehicle_id → vehicle_id и selected_tariff_id → tariff_id: PostgreSQL
не разрешает одинаковые имена входных и выходных аргументов. Деньги — Decimal,
start_time — datetime с часовым поясом; billing_mode равен minute или km.
service_snapshots — JSON-массив `{service_id, unit_price}`, отсортированный по ID.
Он содержит сохранённые rental_services.unit_price, включая бесплатные услуги.

status всегда `active`: это результат исходного старта, даже когда текущая
rentals.status уже completed. Все поля ответа взяты из стартовых снимков.
Повтор не проверяет текущий допуск, долг, цены или доступность справочников;
роль client проверяется заново прежде поиска ключа. Повтор не меняет записи.

Нормализация start_payload: `{vehicle_id, tariff_id, service_ids, promo_code}`.
Услуги сортируются; NULL-массив и пустой массив эквивалентны. Дубликаты, NULL
внутри массива и многомерный массив запрещены. Промокод обрезается по краям и
переводится в верхний регистр; NULL/пустая строка/пробелы означают отсутствие кода.
Ключ уникален в пределах actor_id. Изменение любого из четырёх нормализованных
параметров при том же ключе даёт KEY_REUSED, в том числе после завершения поездки.

Порядок блокировок: users FOR UPDATE → vehicles FOR UPDATE → назначение кода
FOR UPDATE → driving_licenses, license_categories, models, tariffs, services,
promocodes FOR SHARE. Внутри набора услуги и категории блокируются по порядку
ключей. Каждая изменяемая строка читается под блокировкой. Все операции,
изменяющие документы, долг, поездки или ТО, должны соблюдать общий порядок
плана: клиент → машина → связанные строки. Отсутствие строки ТО защищает
блокировка машины при условии соблюдения этого протокола всеми операциями.
Частичные индексы one_active_client/one_active_vehicle остаются последним
барьером, включая записи в обход функции.

После блокировок clock_timestamp() определяет старт и московскую дату.
Возраст ≥18; issue_date ≤ московская дата ≤ expiration_date; требуется точное
совпадение категории модели. Для промокода valid_from ≤ старт < valid_until,
assigned_at ≤ старт, enabled=true и ещё пустые used_at/rental_id. Расходование
назначения, аренда, снимки услуг, rented и аудит сохраняются одной транзакцией.
На старте платежей нет. Время/приборы/скидки берутся из БД, клиент их не задаёт.

Бизнес-исключения: SQLSTATE **P0001**, `diag.message_primary` — точный code,
`diag.message_detail` — JSON `{"field":"имя_входного_поля"}`. Сообщение для
человека формирует API по коду. Не сопоставлять ошибки по локализованному тексту
PostgreSQL. Ошибку всегда обрабатывать после ROLLBACK.

| HTTP | code | field |
|---|---|---|
| 403 | FORBIDDEN | actor_id |
| 403 | DRIVER_NOT_ELIGIBLE | verification_status или driving_license |
| 404 | NOT_FOUND | actor_id или vehicle_id |
| 404 | TARIFF_NOT_FOUND | tariff_id |
| 409 | ACTIVE_RENTAL, OUTSTANDING_DEBT | actor_id |
| 409 | VEHICLE_UNAVAILABLE | vehicle_id |
| 409 | TARIFF_UNAVAILABLE | tariff_id |
| 409 | KEY_REUSED | request_key |
| 422 | TARIFF_REQUIRED | tariff_id |
| 422 | REQUEST_KEY_REQUIRED | request_key |
| 422 | INVALID_SERVICES, DUPLICATE_SERVICES | service_ids |
| 422 | INVALID_PROMOCODE | promo_code |

При 23505 по уникальности start_key или one_active_client/one_active_vehicle
откатить **всю** транзакцию и ограниченно повторить вызов с тем же ключом в новой
READ COMMITTED транзакции: функция прочитает сохранённый результат либо вернёт
актуальную бизнес-ошибку. Прочие 23505 не маскировать. Для 40001/40P01 допустим
такой же ограниченный повтор. Технические ошибки возвращают 500 после отката.
После применения SQL 13 функция SECURITY DEFINER с фиксированным search_path;
API получает EXECUTE без прямой записи. До SQL 13 операции остаются INVOKER,
поэтому применять 13 обязательно перед подключением API.

Тесты `tests/test_start_rental.py` проверяют успешный старт, граничные даты и
топливо, отказы, снимки после изменения справочников и завершения, откат на
последнем UPDATE с повтором ключа, обновление прежней версии функций и гонки
двух соединений. Конкурентный тест ждёт фактического wait_event_type=Lock перед
COMMIT первой транзакции, затем проверяет результат второй.


Итоговая проверка с start_rental (3 декабря 2026): **130 passed**, PostgreSQL
18.7, pytest 9.2.0, изолированный кластер `/tmp/carsharing-test-pg`.
Включены 55 новых проверок старта; `git diff --check` без замечаний.
Целевой PostgreSQL 16 в этом окружении не проверен. Команда полного прогона:

```sh
PGHOST=/tmp PGPORT=55439 PGDATABASE=postgres /tmp/carsharing-test-venv/bin/python -m pytest -q tests
```

## Возврат, повтор оплаты и ТО: контракт для участника 3

Все четыре операции находятся в `sql/08_functions.sql`. HTTP-маршруты здесь
не реализованы. Вызывать параметризованным `SELECT * FROM имя_функции(...)`
в одной READ COMMITTED транзакции; ответ отправлять после COMMIT. `actor_id`
получать только из проверенного токена. Целочисленные приборы и UUID валидировать
в API до SQL: PostgreSQL допускает округление при явном приведении дробных
чисел к integer/smallint. Не передавать исход платежа или время от клиента.

Точные сигнатуры и поля результата:

```sql
finish_rental(actor_id bigint, rental_id bigint, end_km integer,
              end_fuel smallint, request_key uuid)
RETURNS TABLE (
    finished_rental_id bigint, status text, end_time timestamptz,
    final_km integer, final_fuel smallint, distance_km integer,
    price numeric, payment_id bigint, payment_status text, debt numeric,
    vehicle_status text, maintenance_id bigint
)

retry_payment(actor_id bigint, rental_id bigint, request_key uuid)
RETURNS TABLE (
    payment_id bigint, paid_rental_id bigint, amount numeric, status text,
    attempted_at timestamptz, debt numeric
)

open_maintenance(actor_id bigint, vehicle_id bigint, reason text, request_key uuid)
RETURNS TABLE (
    maintenance_id bigint, selected_vehicle_id bigint, origin text,
    saved_reason text, opened_at timestamptz, vehicle_status text
)

close_maintenance(actor_id bigint, maintenance_id bigint, end_km integer,
                  end_fuel smallint, request_key uuid)
RETURNS TABLE (
    closed_maintenance_id bigint, vehicle_id bigint, closed_at timestamptz,
    close_km integer, close_fuel smallint, vehicle_status text
)
```

Каждая функция возвращает ровно одну строку. Имена входных и выходных аргументов
PostgreSQL должны различаться. В JSON API переименовать finished_rental_id и
paid_rental_id → rental_id; final_km/final_fuel → end_km/end_fuel;
selected_vehicle_id → vehicle_id; saved_reason → reason;
closed_maintenance_id → maintenance_id. Деньги сериализовать из Decimal,
время — с часовым поясом. У finish status всегда completed; payment_status —
succeeded/failed. У retry status — исход платежа. У open origin всегда manual,
vehicle_status всегда maintenance. У close vehicle_status всегда available.

Возврат разрешён владельцу с ролью client независимо от допуска, возраста и
текущих прав. Блокировки: клиент FOR UPDATE → машина FOR UPDATE → аренда
FOR UPDATE. После блокировок повторно проверяются владелец, активность, состояние
машины и отсутствие открытого ТО. Одометр не меньше стартового и текущего.
clock_timestamp() после блокировок определяет время завершения; стоимость
вычисляется из rentals.billing_mode/unit_rate/discount_pct и сохранённых
rental_services.unit_price. Завершение, первая оплата на всю цену, приборы,
состояние машины, автоматическое ТО и аудит фиксируются атомарно.
При end_fuel 0–14 создаётся одно auto_low_fuel с reason=low_fuel и source_rental_id;
при 15–100 машина становится available. Ошибка SQL откатывает всё; ожидаемый
отказ имитатора сохраняет completed и failed с долгом.

Повтор оплаты блокирует клиента, затем аренду. Разрешён только владельцу-client,
в том числе blocked. При новом ключе аренда должна быть completed; вся текущая
задолженность равна price минус сумма succeeded. failed не уменьшает долг.
Новая попытка списывает всю задолженность или сохраняет failed на ту же сумму.
При нулевом долге новая попытка не создаётся: ALREADY_PAID.

ТО требует текущей роли admin. Порядок блокировок: машина → запись ТО;
клиентские строки не блокируются. Ручное открытие допускается для available
без активной аренды и открытого ТО. reason нормализуется btrim, пустая причина
запрещена. Закрытие требует открытой заявки, статуса maintenance, отсутствия
активной аренды, одометра ≥ текущего и топлива 15–100. close_km/close_fuel,
closed_by/closed_at/close_key и состояние машины сохраняются одной транзакцией.

### Идемпотентность

Права проверяются прежде ключа, ключ — прежде состояния. Области ключей:
finish — `(user_id, finish_key)`; retry — `(rental_id, request_key)`;
open — `(opened_by, open_key)`; close — `(closed_by, close_key)`.
Разные виды операций имеют независимые области. Ключ оплаты первой попытки
совпадает с finish_key; retry с этим ключом возвращает первую попытку.
Тот же UUID для другой аренды при retry разрешён, поскольку область — аренда.

finish сравнивает ID аренды и finish_payload `{end_km, end_fuel}`. Ответ всегда
использует первую оплату с finish_key, исходный end_fuel и ТО с source_rental_id.
Долг в ответе — долг непосредственно после первой оплаты. Позднейшее погашение,
закрытие ТО, заправка и новая поездка не меняют повторный ответ.

retry возвращает исходную попытку, включая attempted_at и долг после неё:
для succeeded — 0, для failed — amount. Поэтому повтор failed после последующей
успешной оплаты всё ещё показывает исходный долг. Актуальный долг читать
отдельно из состояния аренды/представления. open сравнивает машину и обрезанную
причину; close — ID заявки и сохранённые close_km/close_fuel. Открытие после
закрытия той же заявки возвращает первоначальный ответ maintenance; повторное
закрытие после нового ТО возвращает первоначальный available, не меняя машину.

Изменение объекта или параметров в той же области — KEY_REUSED. После отката
ключ не занят. Уникальные индексы остаются последним барьером. При 23505 именно
по ключам операций откатить всю транзакцию и ограниченно повторить с тем же
ключом: например, два открытия одним администратором разных машин могут
столкнуться по `(opened_by, open_key)`. После повтора будет KEY_REUSED.
Не маскировать остальные 23505. Для 40001/40P01 допустим ограниченный повтор
всей транзакции. При остальных технических ошибках — 500 после ROLLBACK.

### Настройка имитатора

По умолчанию в служебной `payment_simulator_config` одна строка
`singleton=true, decline=false`. Ответственный за демонстрационную БД выполняет
под владельцем миграций (в нужной схеме):

```sql
BEGIN;
UPDATE payment_simulator_config SET decline=true WHERE singleton;
COMMIT;
```

Вернуть успех: та же команда с `decline=false`. Настройка общая для окружения,
действует на новые попытки после фиксации изменения, сохраняется между
соединениями и не меняет уже записанные результаты. Нулевая сумма всегда даёт
succeeded на 0 даже при decline=true. В тестах UPDATE выполняется внутри
откатываемой транзакции. Изменение режима не является HTTP-операцией.

`REVOKE ALL ... FROM PUBLIC` исключает публичное изменение таблицы. Вспомогательная
simulate_payment(amount numeric) RETURNS text имеет SECURITY DEFINER,
search_path=pg_catalog и стандартное SQL-тело BEGIN ATOMIC: ссылка на настоящую
таблицу связывается при создании, подмена через временную таблицу невозможна.
Её единственное повышенное полномочие — чтение настройки. Она не записывает
оплату и не изменяет режим. Пользовательские GUC и параметры API на режим
не влияют. SQL 13 переводит пять операционных функций в SECURITY DEFINER
и ограничивает ACL; повторять его после обновления функций. Участник 3 должен подключать
публичный API отдельной ролью, не владельцем миграций; этой роли нельзя выдавать
права изменения payment_simulator_config, владение таблицей/функцией, членство
в роли владельца или общее право записи во все таблицы схемы. Служебному
администратору приложения не нужны полномочия владельца БД.

### Бизнес-ошибки

SQLSTATE P0001, `diag.message_primary` — точный code,
`diag.message_detail` — JSON `{"field":"имя_поля"}`. Обрабатывать после ROLLBACK.

| HTTP | code | field | Где возникает |
|---|---|---|---|
| 403 | FORBIDDEN | actor_id | Неверная роль во всех четырёх операциях |
| 404 | NOT_FOUND | actor_id, rental_id, vehicle_id или maintenance_id | Объект не найден; чужая аренда скрывается |
| 422 | REQUEST_KEY_REQUIRED | request_key | Все операции, UUID отсутствует |
| 409 | KEY_REUSED | request_key | finish/open/close, изменились объект или параметры |
| 409 | ALREADY_CLOSED | rental_id или maintenance_id | finish/close с новым ключом после закрытия |
| 409 | VEHICLE_UNAVAILABLE | vehicle_id | finish/open/close, состояние машины противоречит операции |
| 422 | INVALID_ODOMETER | end_km | finish/close, NULL либо уменьшение показания |
| 422 | INVALID_FUEL | end_fuel | finish/close, NULL либо вне 0–100 |
| 409 | FUEL_TOO_LOW | end_fuel | close, 0–14% |
| 422 | REASON_REQUIRED | reason | open, NULL либо пустая обрезанная причина |
| 409 | RENTAL_NOT_COMPLETED | rental_id | retry с новым ключом для активной аренды |
| 409 | ALREADY_PAID | rental_id | retry с новым ключом при нулевом долге |

Ошибки типов, формата UUID, дробных показаний и обязательных JSON-полей
участник 3 преобразует в 422 до вызова функций. Технические ошибки не заменять
успешным результатом и не подавлять внутри транзакции запроса.

Обновление существующей установки: `python scripts/migrate.py` автоматически
применяет `08_functions.sql:finish_payment_maintenance_v1`. Повторный запуск
сохраняет данные и режим имитатора; с миграцией индексов 11 — десять записей schema_migrations.

Проверка 3 декабря 2026 года: **217 passed за 12,25 с**, PostgreSQL **18.7**,
pytest 9.2.0, изолированный кластер `/tmp/carsharing-test-pg`. Добавлены 87
интеграционных проверок в `tests/test_finish_maintenance.py`, включая 12
сценариев с двумя соединениями, границы 0/14/15/100%, снимки цены, нулевую
стоимость, отказ/погашение, области ключей, исходные ответы после последующих
операций, ограничения настройки имитатора, подмену search_path, обновление
старой заполненной установки и полный откат данных/аудита/ключей при SQL-сбое.
Предыдущие 130 тестов также проходят. `git diff --check` без замечаний.
Целевой PostgreSQL 16 в этом окружении не проверен.

```sh
PGHOST=/tmp PGPORT=55439 PGDATABASE=postgres /tmp/carsharing-test-venv/bin/python -m pytest -q tests
```


## Завершение этапов 03–04

Добавлены SQL 11–13, воспроизводимые планы, роль API, тест с общим барьером двух
сессий и откат завершения под ролью API после записи платежа перед UPDATE машины.
Тесты сравнивают данные и аудит, повторяют ключ после сбоя; проверяют запрет
прямой записи/назначения admin, подмены search_path и временной таблицы users,
повторное применение SQL 13. Финальный отчёт — [verification.md](verification.md).

## Перенос участника №2 на Python: этап 2/5

`app/rental_start.py` добавляет альтернативный сервис без переключения HTTP.
`start_rental(session, actor_id, vehicle_id, tariff_id, service_ids, promo_code,
request_key)` возвращает словарь с точными именами полей SQL start_rental,
включая selected_vehicle_id/selected_tariff_id. Деньги — Decimal, время — aware
datetime. `request_key` соответствует rentals.start_key. Прикладная граница
передаёт типизированные bigint/UUID, как при SQL-вызове; actor_id берётся из
проверенной аутентификации. Бизнес-отказы — ApiError с прежними status_code,
code и field; технические исключения SQLAlchemy не маскируются.

Для самостоятельной операции вызывайте `run_start_rental(factory, ...)`:
он использует Session/operation этапа 1 и возвращает результат после COMMIT.
Для композиции вызывайте `start_rental` внутри `operation(factory, actor_id)`;
при исключении откатывайте весь блок, не продолжайте транзакцию после отказа.
Сам сервис делает flush, но не commit/rollback. В Session не должно быть
посторонних незавершённых изменений. Отправка ответа допускается только после
успешного выхода из operation.

Порядок блокировок совпадает с SQL: клиент FOR UPDATE → машина FOR UPDATE →
назначение промокода FOR UPDATE → права/категории, модель, тариф, услуги по ID,
промокод FOR SHARE. ORM-запросы блокировки используют populate_existing:
предварительно загруженные объекты перечитываются после ожидания. Время берётся
через clock_timestamp после блокировок; дата прав и возраста — Europe/Moscow.
Нормализация promo_code использует встроенные btrim/upper PostgreSQL, чтобы
сохранить правила регистра действующей БД, включая Unicode; Python upper может
дать другой результат. None услуг означает пустой список, порядок сортируется,
повторы и вложенные/NULL элементы отклоняются до проверки ключа.

Роль проверяется до ключа. Ключ проверяется до актуальных бизнес-условий.
Повтор восстанавливает первоначальные снимки из rentals/rental_services,
возвращает status=active даже после SQL-завершения поездки и не расходует код
повторно. Под другим набором нормализованных параметров возвращается KEY_REUSED.
Аренда, услуги, расходование кода, машина и SQL-аудит фиксируются атомарно;
app.actor_id установлен локально в той же транзакции. Аудит остаётся в триггере.
Ограничения и частичные уникальные индексы БД остаются последним барьером.

Обёртка ограничена тремя попытками: 40001, 40P01 и 23505 только для трёх
ограничений START_CONFLICTS. Каждая следующая попытка использует новую Session
после полного отката. На исчерпании попыток — прежний 409 для известного
ограничения либо 503 TEMPORARILY_UNAVAILABLE для транзакционного конфликта.
Прочие ограничения/SQL-ошибки проходят наружу после отката.

Отличия интерфейса реализации: Python принимает Session и бросает ApiError
вместо P0001; готовая обёртка управляет повтором транзакций. Действующий
Rentals.start по-прежнему вызывает SQL через ограниченную API-роль. Прямых прав
записи этой роли сервис не добавляет; подключение Python к API и привилегии —
последующий этап. SQL 08–13 и миграции не менялись.

`tests/test_python_rental_start.py` содержит сценарии SQL/Python-сопоставления,
снимков/аудита/повторов после завершения, группы бизнес-отказов с проверкой
полных строк до отката тестовой установки, промокодов, московских границ дат,
позднего SQL-сбоя и повторов конфликтов. Гонка двух независимых Session
с барьером проверяет фактическое ожидание Lock и итоговые строки; отдельный
сценарий меняет тариф во время ожидания FOR SHARE при закешированном ORM-объекте.

Проверка 9 декабря 2026 года: Python 3.14.10, SQLAlchemy 2.0.44,
psycopg 3.3.9, pytest 9.2.0. На PostgreSQL 18.7 профиль сервиса, фундамента и
прежнего SQL-старта — **107 passed**. Дополнительный полный прогон выявил 11
отказов старых тестов: десять проверок RESOURCE_IN_USE при удалении связанных
данных и одна проверка, требующая server_version_num 16. Все 11 воспроизведены
на неизменённом origin/main (0ea2d7c); в SQL/CRUD этого этапа исправления не
вносятся. Полный набор на коммите d679164 на целевой версии PostgreSQL 16.13:
**917 passed, 1 warning за 268,36 с**. Предупреждение — существующее
StarletteDeprecationWarning об httpx в TestClient.
`pip check` и `git diff --check` прошли. Для полного прогона использован отдельный
Docker-кластер с Unix-сокетом, без подключения к рабочей БД:

```sh
PGHOST=/tmp/p2-rental-pg16-socket PGPORT=5432 PGDATABASE=postgres PGUSER=postgres \
  /tmp/p2-orm-venv/bin/python -m pytest -q tests
```

После ревью бизнес-отказы, граничные даты прав и конфликты повторов переведены
на pytest.mark.parametrize с именованными случаями. Каждый случай получает
собственную БД-схему через rental_database; завершённые аренды и платежи других
случаев не наследуются. Unicode-нормализация проверяется отдельным тестом.
Добавлены проверки исчерпания трёх попыток для всех пяти известных конфликтов
(409/503, полный откат и повтор с тем же ключом после устранения сбоя) и
проброса настоящего постороннего services_name_key без повтора (одна попытка).
Число попыток измеряется неоткатываемой PostgreSQL-последовательностью,
содержимое таблиц и аудита сравнивается до и после отказа. Изменены только
тесты и документация; код сервиса, SQL и миграции не менялись.
Проверка после ревью: `tests/test_python_rental_start.py` на PostgreSQL 16.13 —
**48 passed за 6,57 с**; `git diff --check` прошёл. Полный набор повторно
не запускался: результат 917 passed выше относится к d679164 до параметризации.
