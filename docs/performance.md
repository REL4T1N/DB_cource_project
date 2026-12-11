# Производительность SQL

Проверка 10 декабря 2026 года: PostgreSQL 16.15, Python 3.12.14,
baseline_v1 и последующие миграции. Замер использует собственную временную
схему, load=100000 completed + 20 active, seed=42, batch_size=500.
Рабочие схемы не меняются; после замера техническая схема удаляется.

## Воспроизведение

Операторские PG*/PGOPTIONS должны указывать на тестовую БД, где можно
CREATE SCHEMA. Role, DateStyle, таймауты и прочие параметры сохраняются:

```sh
python -m scripts.benchmark --output docs/performance_sql
```

Benchmark использует текущие baseline/migrations без записи успешных версий
в журнал и без ACL API. В before исключается только baseline/03_indexes.sql:
остаются 42 индекса, включая PK, уникальные и частичные индексы целостности.
В after добавляются три индекса чтения; итог — 45 индексов. Эта техническая
схема не считается готовой установкой API ни до, ни после добавления индексов.
Обычный migrate всегда устанавливает все индексы.

## Данные и результаты

Запросы находятся в [performance.sql](../sql/analytics/performance.sql).
Перед каждой серией выполняется ANALYZE. Один прогрев и три замера
EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) используют одинаковые данные и параметры.

| Запрос | Параметры | Медиана before, мс | Медиана after, мс |
|---|---|---:|---:|
| Каталог машин | after_id=0, LIMIT 50 | 0,352 | 0,328 |
| Успешные оплаты | 1–2 февраля 2025, московское время | 5,750 | 0,152 |
| История клиента | client_id=2, 2025–2030, LIMIT 50 | 3,835 | 0,204 |

Сохранены [metadata](performance_sql/metadata.json) и 18 полных JSON-планов:
performance_sql/{before,after}_{1,2,3}_{1,2,3}.json.
Индексы after: available_vehicles_id, successful_payments_time,
client_rentals_time; другие индексы не удаляются и не пересоздаются.

Метрики генератора и fingerprints всех 14 таблиц —
[sql_performance_generator.json](sql_performance_generator.json).
Два независимых demo и два load совпали; время генерации load до COMMIT —
127,455 / 127,500 с, 9383 SQL-вызова. Отдельная генерация для benchmark —
126,820 с. Числового SLA нет.

Полная приёмка и окружение описаны в
[плане SQL-рефакторинга](sql_refactoring_phases.md).
Старые JSON-замеры удалены; их история сохраняется в Git.
