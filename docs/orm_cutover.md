# Итоговое переключение на Python и ORM

> Исторический документ предыдущей архитектуры. Прежняя SQL-цепочка удалена; её команды не являются инструкцией текущего развёртывания. Актуальны [README](../README.md) и [спецификация SQL baseline](sql_refactoring_spec.md).

Фаза 9, 10 декабря 2026 года. Основание: [спецификация](orm_refactoring_spec.md) и [план фаз](orm_refactoring_phases.md). Текущая схема — 55, снимок ACL — 56.

FastAPI/Pydantic отвечают за HTTP, Python-сервисы — за полномочия, предметные решения и расчёты. Синхронный SQLAlchemy ORM выполняет обычные чтения и записи. CSV и исторический генератор записывают порции через SQLAlchemy в одной транзакции. PostgreSQL сохраняет ограничения, SQL-аудит, защитные триггеры и аналитику. Модели не создают схему при запуске API.

## Реестр удалённых функций и потребителей

Все 35 точных сигнатур сохранены в машинном [реестре](../scripts/retired_functions.py). DROP выполняется без CASCADE, вызывающие функции удаляются раньше общих функций чтения, расчёта и имитатора. Исторические SQL-файлы не изменены.

| Исторические функции | Текущие потребители и замена | Проверки |
| --- | --- | --- |
| register_client, find_account_credentials, get_user_profile, provision_admin | app/accounts.py; scripts/create_admin.py; регистрация, вход, профиль и операторское создание администратора | test_auth.py, test_administration.py, test_python_accounts.py |
| submit_driving_license, list_verifications, get_verification_card, decide_verification | app/verifications.py через app/administration.py | test_verifications.py, test_python_verifications.py |
| set_client_block | app/client_blocking.py | test_blocking_api.py, test_python_blocking.py |
| save_brand, save_model, get_catalog_entry, delete_catalog_entry, list_catalog | app/catalog.py, app/fleet_queries.py | test_catalog_api.py, test_python_fleet.py |
| create_vehicle, patch_vehicle, delete_vehicle, get_vehicle_card, list_vehicles | app/vehicles.py и общие app/vehicle_rules.py | test_vehicles_api.py, test_python_fleet.py, test_import.py |
| offer_operation, list_offers, available_vehicle_tariffs | app/offer_operations.py, app/offers.py, app/rental_queries.py | test_offers_api.py, test_python_offers.py |
| save_promocode, promocode_card, assign_promocode, list_promocodes | app/promocode_operations.py, app/promocodes.py | test_promocodes_api.py, test_python_offers.py |
| start_rental, finish_rental, retry_payment | app/rental_start.py, app/rental_finish.py, app/payments.py | test_python_rental_start.py, test_python_finish_payments.py, HTTP-проверки аренды и оплаты |
| open_maintenance, close_maintenance, list_maintenance, get_maintenance_card | app/maintenance_operations.py, app/maintenance_queries.py | test_python_maintenance.py, test_maintenance_api.py |
| calculate_price, simulate_payment | app/pricing.py, app/payments.py; таблица payment_simulator_config сохранена | test_python_foundation.py, test_python_finish_payments.py, test_generator.py |

Исторический генератор sql/03_seed.sql вызывал calculate_price; новый генератор его не исполняет. sql/04_import.sql содержит прежний импорт и больше не используется CLI. Внутренние SQL-вызовы старых команд удаляются вместе с вызывающими функциями. Механизм app/database.call_function допускает только три сохранённых отчёта. Названия команд в таблицах сопоставления конфликтов используются Python-транзакциями, не являются SQL-вызовами.

Прямые SQL-наборы test_start_rental.py, test_finish_maintenance.py, test_api_role.py заменены действующими Python/HTTP-наборами из таблицы. SQL-эталоны внутри Python-тестов удалены; ожидаемые цены, снимки, ошибки и последствия задаются независимо. Старые команды выполняются только до миграции 55 при подготовке исторических установок в upgrade-проверках блокировок, парка, предложений и полного цикла. test_python_rental_cycle.py сохраняет старые SQL-чеки и проверяет их повтор через Python и HTTP после обновления.

## Сохранённый SQL

| Объекты | Назначение |
| --- | --- |
| prevent_odometer_decrease, protect_completed_rental | Два защитных триггера, включая запрет UPDATE completed без изменения значения |
| record_entity_audit | AFTER-аудит машин и аренд, прежние поля и транзакционный автор |
| verification_audit_state, record_verification_audit | Узкий SQL-аудит событий допуска и блокировок; без паролей, номеров документов, текста причин и payload |
| report_monthly_revenue, report_current_debts, report_analytics | Три защищённые SQL-точки входа девяти отчётов |
| Представления, материализованная выручка и lock-проекции | Аналитика и технические блокировки; старые представления карточек сохранены без прав backend |

## Установка и обновление

Используйте [команды README](../README.md#обновление-заполненной-базы). Подготовка выполняет историю миграций по порядку, затем только текущий полный снимок ACL 56. Исторические ACL 13–54 не применяются повторно. Старые записи журнала сохраняются. Backend — ограниченный LOGIN carsharing_backend с группой carsharing_api; владелец carsharing_owner не имеет LOGIN. Backend не может менять роль пользователя, историю платежей, журнал миграций или audit_log.

Перед обновлением сохраните резервную копию, остановите старый API, соберите текущий образ, выполните setup migrate и запустите API. Обновление не запускает seed/import и не пересчитывает историю. Повторите прежние запросы с исходными UUID и payload; после обновления и двух повторов подготовки ID, деньги, документы, назначения, payload и исходные чеки сохраняются.

После удаления функций мигратор требует полную историю схемы и обновлений 08. Маркер orm_cutover_55 на users сохраняется независимо от строк schema_migrations: потеря записей 55/56 или всех строк не разрешает восстановить старые определения. Отсутствие таблицы журнала в заполненной схеме также останавливает подготовку. Ошибка возникает до исполнения исторических миграций, транзакция откатывается. Повреждённую историю восстанавливают из достоверной копии. Готовность требует все версии, ACL 56 и отсутствие всех удалённых имён функций, включая посторонние перегрузки.

## Приёмка

Изолированный PostgreSQL 16 запускается через docker-compose.test.yml; рабочие volume не используются. Полный pytest включает чистую установку, заполненное обновление с SQL-ключами старой версии, два повтора, ограниченный LOGIN, восстановление ACL, повреждение каждой записи истории, защиту аудита, конкурентные команды, CSV, demo/load и все девять отчётов.

Команда: `docker compose -p carsharing-orm-phase9 -f docker-compose.test.yml up --build --abort-on-container-exit --exit-code-from tests`. Итог выполненного прогона фиксируется в [записи фазы 9](orm_refactoring_phases.md#фаза-9-удаление-legacy-функций-и-приёмка-обновления).

10 декабря 2026: полный Compose-прогон — **1011 passed** за 879,04 с; финальный адресный набор защиты журнала и обновлений с ACL 52/54 — **39 passed** за 12,44 с. Отдельный runtime-проект подтвердил работу настоящего Uvicorn API, ограниченного LOGIN, девяти отчётов и повторов подготовки demo-базы. PostgreSQL 16.15, Python 3.12. Тестовые проекты удалены; рабочие базы пользователя не изменялись.
