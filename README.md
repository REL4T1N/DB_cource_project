# Каршеринг

Курсовой проект по базам данных: аренда автомобилей, оплата поездок, обслуживание и отчёты. Стек: FastAPI, SQLAlchemy, PostgreSQL 16. Интерфейс для демонстрации — Swagger UI. Оплата имитируется.

## Расстояние поездки

После [миграции 0003](sql/migrations/0003_derived_distance.sql) в `rentals` остаются два показания одометра. Расстояние в километрах равно `end_km - start_km`. Поле `distance_km` доступно в чеке, истории, `v_rental_details` и `v_rental_cards`. До возврата расстояние равно `NULL`, при одинаковых показаниях — нулю. Уменьшение показаний запрещено.

Для перехода с предыдущей версии проекта с другой контрольной суммой исходной схемы, нужна пустая схема. Перед запуском укажите в `.env` новое имя, например `DB_SCHEMA=carsharing_v2`, и выполните шаги ниже. Старая схема сохранится. Пользователи и поездки в новую схему автоматически не переносятся. Повторно запускать `seed-demo` на заполненной схеме нельзя.

## Запуск

Нужны запущенный Docker и Docker Compose с поддержкой `--wait`. Команды выполняются из корня проекта.

1. Скопируйте `.env.example` в `.env`, если файла ещё нет:

   ```sh
   cp .env.example .env
   ```

2. Заполните в `.env`:

   - `POSTGRES_PASSWORD` — пароль PostgreSQL.
   - `API_DB_PASSWORD` — отдельный пароль подключения API к БД.
   - `JWT_SECRET` — случайная строка для подписи токенов, от 32 символов.

   Остальные значения можно оставить по умолчанию.

3. Соберите проект, подготовьте БД и запустите API:

   ```sh
   docker compose build api setup
   docker compose up -d --wait db
   docker compose run --rm setup migrate
   docker compose run --rm setup seed-demo
   docker compose up -d --wait api
   ```

   `seed-demo` создаёт 1000 завершённых поездок и связанные данные. Выполняется один раз на пустой БД, до создания аккаунтов.

4. Создайте администратора в интерактивном терминале:

   ```sh
   docker compose exec api python -m scripts.create_admin
   ```

   Введите данные аккаунта и пароль длиной 12–128 символов. На запрос учётных данных оператора БД укажите `POSTGRES_USER` и `POSTGRES_PASSWORD` из `.env`.

Откройте [Swagger UI](http://localhost:8000/docs). Проверка готовности: [GET /health](http://localhost:8000/health) → `{"status":"ok"}`.

## Демонстрация

Все запросы выполняются в Swagger через **Try it out → Execute**. Примеры тел запросов уже заполнены; заменяйте идентификаторы на полученные в ответах.

1. **Аккаунты.** Создайте двух клиентов через `POST /auth/register` с разными email и телефонами, пароль — от 12 символов. Демонстрационные аккаунты из генератора не имеют паролей для входа.
2. **Вход.** Для администратора и каждого клиента выполните `POST /auth/login`. Вставьте полученный `access_token` в **Authorize**. При смене роли меняйте токен; для параллельной работы используйте отдельные профили браузера.
3. **Допуск.** Каждый клиент отправляет `PUT /me/driving-license`: уникальный номер, действующие даты, категория `B`. Администратор читает `GET /admin/verifications/{user_id}` и отправляет `POST /admin/verifications/{user_id}/decision` с `decision: "approve"` и `expected_version`, равной `review_version` из карточки. До одобрения старт поездки возвращает `403 DRIVER_NOT_ELIGIBLE`.
4. **Выбор машины.** Под клиентом откройте `GET /vehicles/available`, выберите машину и тариф из её `tariffs`. Для показа пагинации задайте `limit=1`, затем `offset=1`.
5. **Аренда.** Отправьте `POST /rentals` с выбранными `vehicle_id` и `tariff_id`; `service_ids` можно оставить пустым, `promo_code` — `null`. Ответ `201` содержит `rental_id`, `start_km` и условия расчёта. Попытка второго клиента взять ту же машину вернёт `409 VEHICLE_UNAVAILABLE`.
6. **Возврат и оплата.** Под первым клиентом вызовите `POST /rentals/{id}/finish`: `end_km` — полученный `start_km` плюс 10, `end_fuel` — `14`. Поездка станет `completed`, ответ покажет стоимость и результат оплаты. Машина перейдёт в `maintenance`, появится `maintenance_id`.
7. **Обслуживание.** Под администратором вызовите `POST /maintenance/{id}/close` с пробегом из возврата и `end_fuel: 15`. Машина снова станет `available`. При топливе ниже 15% закрытие вернёт `409 FUEL_TOO_LOW`.
8. **Отчёты.** Под администратором откройте `GET /reports/4` — выручка по месяцам, `GET /reports/9` — должники. Для отчёта 4 укажите `from` и `to` в ISO 8601 с часовым смещением, например `2026-01-01T00:00:00+03:00` и `2027-01-01T00:00:00+03:00`.

Для старта, возврата, оплаты и операций ТО обязателен заголовок `Idempotency-Key` — UUID. Для каждой новой операции используйте новый ключ. Повтор с прежним ключом и теми же данными возвращает исходный результат без повторного выполнения. В PowerShell UUID можно получить командой `[guid]::NewGuid()`.

## Повторный запуск и остановка

```sh
docker compose up -d --wait db api
docker compose logs --tail=100 api db
docker compose down
```

`down` сохраняет данные БД. Флаг `-v` удалит их. Повторять `seed-demo` не нужно.

## Тесты

Короткий набор проверяет основные сценарии, ограничения БД, откат транзакций, конкурентную аренду и отчёты. Запускается в отдельной временной БД:

```sh
docker compose -p carsharing-tests -f docker-compose.test.yml build tests
docker compose -p carsharing-tests -f docker-compose.test.yml up -d --wait db
docker compose -p carsharing-tests -f docker-compose.test.yml run --rm tests python -m pytest --demo -vv tests
docker compose -p carsharing-tests -f docker-compose.test.yml down
```

Для полного набора уберите `--demo`. Последнюю команду выполняйте после завершения тестов.

## Материалы

- [Предметная область и модель данных](Предметная_область.md)
- [Схема и ограничения БД](sql/baseline/)
- [SQL-отчёты](sql/analytics/reports.sql)
- [Результаты оптимизации](docs/performance.md)
