# Ручной эксперимент v0 (SQL) / v1 (Python)

Это сравнение похожих бизнес-сценариев, а не доказательство строгой эквивалентности.
**Обе версии используют одну и ту же БД. Любой успешный новый вызов меняет её состояние.**
Результат зависит от предыдущих вызовов, времени и подготовленного пользователем состояния.
Автоматического восстановления исходного состояния между запросами нет.
Старые маршруты без `/api/v*` продолжают использовать Python и прежние контракты.

## Ветка, права и запуск

Ветка эксперимента: `experiment/p2-v0-v1-api`, создана от актуального `origin/main`.
Для получения опубликованной ветки:

```sh
git fetch origin
git switch experiment/p2-v0-v1-api
# Если локальной ветки ещё нет:
# git switch --track origin/experiment/p2-v0-v1-api
```

Сначала выполните штатную установку/обновление из README и задайте секреты в локальном
`.env`. Эксперимент использует те же схему, роли и данные; не запускайте генератор
повторно для заполненной БД. Мигратор **никогда** не включает экспериментальные права.
Остановите API, подготовьте права и запустите явный Compose overlay:

```sh
docker compose stop api
docker compose build api setup
docker compose run --rm setup migrate
docker compose run --rm --entrypoint python setup -m scripts.experiment_permissions enable
docker compose -f docker-compose.yml -f docker-compose.experiment.yml up -d api
curl --fail http://localhost:8000/health
```

Откройте http://localhost:8000/docs. Группы: **«Сравнение v0 · SQL»** и
**«Сравнение v1 · Python»**. Авторизация общая: зарегистрируйте двух клиентов,
получите JWT через `/auth/login`, подготовьте допуск по README. Отдельный admin
создаётся `python -m scripts.create_admin`. В Swagger используйте Authorize с токеном
нужного клиента или администратора. actor_id в тело запроса не передаётся: он поступает
только из JWT после чтения текущего пользователя в БД.

При локальном запуске настройте операторские `PG*` (доступ владельца через SET ROLE)
и `DB_SCHEMA`, затем выполните:

```sh
python -m scripts.experiment_permissions enable
# DB_* и JWT_SECRET — штатные настройки backend, не операторские полномочия.
uvicorn app.experiment:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Не указывайте пароли в командной строке и не коммитьте `.env`. Оператор использует
свою среду/`.pgpass`; backend — обычную роль `carsharing_backend`.

Команда enable атомарно и повторяемо настраивает только пять исторических операций:
SECURITY DEFINER с владельцем `carsharing_owner`, `search_path=pg_catalog,<схема>,pg_temp`,
EXECUTE для `carsharing_api`, без PUBLIC EXECUTE. Это необходимо, потому что старые
функции читают полные строки и блокируют таблицы, доступ к которым ограничен после
переноса в ORM. Прямые права приложения на таблицы, триггеры, аудит и миграции не меняются.
Прямой доступ с учётными данными backend остаётся доверенной серверной границей:
как и у старого API, SQL-функция сама не проверяет JWT.

При создании экспериментального приложения проверяются наличие всех пяти функций,
владелец, SECURITY DEFINER, фиксированный search_path и эффективный EXECUTE текущей
роли. Неподготовленная схема останавливает запуск с инструкцией, до первого HTTP-запроса.
Проверка выполняется при запуске; не отзывайте права у работающего экземпляра.

## Локальный Linux: ошибка DOCKER-FORWARD

Если Docker не может создать bridge-сеть с ошибкой `No chain/target/match by that name`
для `DOCKER-FORWARD`, предусмотрен отдельный overlay. Он использует сеть хоста,
сохраняет тот же том и `.env`, привязывает PostgreSQL к `127.0.0.1:55432`,
экспериментальный API — к `127.0.0.1:8000`. Оба порта должны быть свободны.
Этот вариант не требует перезапуска Docker или изменения iptables.

Из корня репозитория выполняйте команды отдельными строками:

```sh
docker compose build api setup
docker compose -f docker-compose.yml -f docker-compose.host.yml up -d db
docker compose -f docker-compose.yml -f docker-compose.host.yml run --rm setup migrate
docker compose -f docker-compose.yml -f docker-compose.host.yml run --rm --entrypoint python setup -m scripts.experiment_permissions enable
docker compose -f docker-compose.yml -f docker-compose.host.yml up -d api
```

Swagger: http://localhost:8000/docs. `docker-compose.host.yml` уже выбирает
экспериментальную фабрику; overlay `docker-compose.experiment.yml` здесь не нужен.
При дальнейших командах используйте те же два `-f`. Для отзыва прав:

```sh
docker compose -f docker-compose.yml -f docker-compose.host.yml stop api
docker compose -f docker-compose.yml -f docker-compose.host.yml run --rm --entrypoint python setup -m scripts.experiment_permissions disable
```

Проверка этого варианта 9 декабря 2026 года: миграции и enable завершились успешно,
`/health` и `/docs` вернули 200, OpenAPI содержит все 10 версионных маршрутов
с обеими экспериментальными группами. Контейнеры проекта оставлены работающими
для локального использования.

## Пять пар сценариев

Заранее создайте **два независимых похожих набора**, например A для v0 и B для v1:
два допущенных клиента без активной поездки и долга, две доступные машины, подходящий
тариф (для удобства km), одинаковые услуги. Для ручного ТО нужны ещё две доступные
машины. Для оплаты используйте разные завершённые поездки с долгом.
Не выбирайте одну машину/активного клиента для двух новых последовательных стартов.

Везде нужен заголовок `Idempotency-Key: <новый UUID>` и Bearer JWT.
Для **каждой новой операции создавайте новый UUID**, включая другую версию.
Повтор того же UUID с прежним телом проверяет идемпотентность, а не запускает
второй сценарий. Пространство ключей и сохранённые результаты общие для версий:
повтор через другую версию может вернуть результат первой операции.

| Операция | SQL | Python | Тело / ожидаемый статус |
|---|---|---|---|
| Старт | POST `/api/v0/rentals` | POST `/api/v1/rentals` | `{"vehicle_id": <A/B>, "tariff_id": <ID>, "service_ids": []}` → 201 |
| Возврат | POST `/api/v0/rentals/{id}/finish` | POST `/api/v1/rentals/{id}/finish` | `{"end_km": <текущий+10>, "end_fuel": 14}` → 200 |
| Повтор оплаты | POST `/api/v0/rentals/{id}/payments` | POST `/api/v1/rentals/{id}/payments` | Без тела → 201 |
| Открытие ТО | POST `/api/v0/maintenance` | POST `/api/v1/maintenance` | admin, `{"vehicle_id": <отдельная A/B>, "reason": "Осмотр"}` → 201 |
| Закрытие ТО | POST `/api/v0/maintenance/{id}/close` | POST `/api/v1/maintenance/{id}/close` | admin, `{"end_km": <не меньше текущего>, "end_fuel": 80}` → 200 |

Подставляйте ID из ответа соответствующего сценария. Возврат с 14% автоматически
открывает ТО. Для пары ручного открытия используйте отдельные машины; закрыть можно
созданные вручную заявки. Закрытие с 14% даёт 409 FUEL_TOO_LOW, с 15% и новым UUID — 200.

Для демонстрации долга включите отказ имитатора **до обоих возвратов**. Операторское
подключение `psql` должно использовать те же PG* и DB_SCHEMA:

```sh
psql -X -v ON_ERROR_STOP=1 -v schema="$DB_SCHEMA" <<'SQL'
BEGIN;
SET LOCAL ROLE carsharing_owner;
SET LOCAL search_path TO :"schema";
UPDATE payment_simulator_config SET decline=true WHERE singleton;
COMMIT;
SQL
```

Оба возврата получают failed и долг при положительной цене. Затем тем же SQL установите
`decline=false` и выполните два платежа по **разным** завершённым поездкам с новыми UUID.
Не используйте `{}` в качестве тела оплаты. Отказ имитатора — успешный HTTP-ответ
с failed, а не техническая ошибка. Настройка имитатора общая для обеих версий и
остального API; после демонстрации верните `decline=false`.

## Что сравнивать

| Предмет | Наблюдение |
|---|---|
| Контракт | HTTP-статус, код ошибки и поле ошибки; одинаковые тела, заголовки и модели пары. |
| Цена | Тарифный снимок, услуги, скидка, дистанция; минутная цена зависит от фактического времени. |
| Оплата и долг | failed/succeeded, сумма попытки, оставшийся долг; платежи в карточке `/rentals/{id}`. |
| Машина | rented после старта; актуальные пробег/топливо и available/maintenance после возврата. |
| ТО | Автоматическая заявка при 14%; ручная причина и автор; показания и статус после закрытия. |
| Аудит | Оператор читает audit_log в выбранной схеме: rentals/vehicles, actor_id, действие, старые/новые данные. |
| Ключи | Повтор UUID и прежнего тела сохраняет исходный ответ и не добавляет записи; изменённое тело даёт KEY_REUSED там, где есть payload. |

Новые ID и времена между сценариями не равны по определению. Не сравнивайте их
буквально и не требуйте одинаковых результатов последовательных вызовов на общей БД.
Аудит начального наполнения может иметь actor_id=NULL; для операций API ожидается
проверенный клиент или admin. Пропуски последовательностей после отката допустимы.

## Отзыв прав и обычный режим

Остановите эксперимент, отключите права (команда повторяема), вернитесь к обычному API:

```sh
docker compose -f docker-compose.yml -f docker-compose.experiment.yml stop api
docker compose run --rm --entrypoint python setup -m scripts.experiment_permissions disable
docker compose up -d api
```

Локально: остановите uvicorn, выполните `python -m scripts.experiment_permissions disable`
под операторскими PG*, затем запустите `uvicorn app.main:create_app --factory`.
Disable отзывает EXECUTE у PUBLIC и группы приложения, возвращает пяти функциям
SECURITY INVOKER и сбрасывает их локальный search_path к исходным определениям SQL 08.
Данные операций сохраняются. Перед штатными миграциями также отключайте эксперимент:
повторная настройка ACL отзывает EXECUTE и потребует явного enable при следующем запуске.
Никакие права не восстанавливаются неявно.

## Проверки

Используйте только отдельную тестовую БД. Фикстуры создают и удаляют собственные схемы,
но подготовка тестов также настраивает общие роли кластера, поэтому пользовательская
рабочая БД/кластер для автоматических тестов не подходит.

```sh
# PG* должны указывать исключительно на тестовый PostgreSQL 16.
python -m pytest -q tests/test_p2_comparison.py
python -m pytest -q tests
```

Сценарии проверяют все пять команд каждой версии, выбор реализации, COMMIT,
идемпотентность, бизнес-отказы, JWT/роли/свежий допуск, полный откат после записи платежа,
обратимые права и сохранность запретов на секреты, аудит и уменьшение пробега.
Контракты OpenAPI сопоставляются без автоматически сгенерированных описательных title.

Приёмка 9 декабря 2026 года: отдельный контейнер `postgres:16`, PostgreSQL
**16.13 (Debian 16.13-1.pgdg13+1)**, tmpfs для данных, `--network none`,
Unix-сокет `/tmp/p2-experiment-socket`. Рабочие БД пользователя не использовались.
Python 3.14, зависимости из существующего тестового venv.

```sh
PGHOST=/tmp/p2-experiment-socket PGDATABASE=carsharing_test PGUSER=postgres \
  /tmp/p2-orm-venv/bin/python -m pytest -q --tb=short tests/test_p2_comparison.py
# 9 passed, 1 warning in 5.47s

PGHOST=/tmp/p2-experiment-socket PGDATABASE=carsharing_test PGUSER=postgres \
  /tmp/p2-orm-venv/bin/python -m pytest -q tests
# 1023 passed, 1 warning in 298.73s (0:04:58), exit 0

docker build --network host --target test -t p2-experiment-tests-image .
# Успешная сборка штатного Dockerfile.
docker compose -f docker-compose.yml -f docker-compose.experiment.yml config --no-interpolate -q
# exit 0
/tmp/p2-orm-venv/bin/python -m pip check
# No broken requirements found.
git diff --check
# exit 0
```

Предупреждение Starlette относится к будущей замене httpx в TestClient.
Полный лог — `/tmp/p2-experiment-full.log` на машине проверки; сборка —
`/tmp/p2-experiment-build.log`. Тестовый контейнер после проверки удалён.
Основной стек Compose с bridge-сетью и опубликованным портом в тестовой приёмке не запускался;
HTTP-сценарии выполнены через TestClient с реальным ограниченным LOGIN PostgreSQL.
Тесты внутри собранного Docker-образа отдельно не запускались.
