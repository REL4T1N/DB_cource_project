# Основа серверной логики: контракт передачи

Реализованы основа этапа 03 и транзакционный start_rental. Операции
finish_rental, retry_payment, open_maintenance, close_maintenance и API пока
не реализованы. Файлы 01–07 и существующие данные не изменяются.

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

Будущая транзакционная функция после проверки actor_id и полномочий, до первого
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
проверенного токена, функция проверяет пользователя и полномочия в БД. На этапе
ролей запретить API прямые изменения защищённых таблиц и audit_log, выдать EXECUTE
только на проверяющие функции операций. Их SECURITY DEFINER должен иметь
фиксированный безопасный search_path; владелец операций должен иметь INSERT в
журнал. Текущий audit trigger работает с правами вызывающего и не повышает их;
таблица назначения явно выбирается в схеме исходной таблицы независимо от
search_path вызывающего. До реализации функций и ролей это основа аудита,
а не защищённый от владельца БД журнал.

## Миграции и проверка

Обычный мигратор применяет 01, 02, 05, 07, 08, 09, 10 одной транзакцией под
существующей advisory-блокировкой и пропускает записанные версии.
Для ранее применённого 08 мигратор дополнительно один раз выполняет обновлённый
08 и записывает версию `08_functions.sql:start_rental_v1`. Обе функции используют
CREATE OR REPLACE; таблицы и история не пересоздаются. Новый запуск сохраняет
восемь записей версий, повторный запуск ничего не меняет. Файлы наполнения,
импорта, аналитики, замеров и выдачи ролей автоматически не запускаются.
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
Функция SECURITY INVOKER; разграничение EXECUTE/прямой записи и SECURITY DEFINER
с безопасным search_path остаётся отдельной задачей этапа прав, как описано выше.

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
