# Python maintenance (stage 4)

> Исторический документ предыдущей архитектуры. Прежняя SQL-цепочка удалена; её команды не являются инструкцией текущего развёртывания. Актуальны [README](../README.md) и [спецификация SQL baseline](sql_refactoring_spec.md).

> Исторический отчёт. Текущая архитектура, развёртывание и состав функций: [приёмка ORM](orm_cutover.md), [спецификация](orm_refactoring_spec.md). Команды и SQL-функции ниже относятся к прежнему этапу.

`app.maintenance_operations` exposes `open_maintenance` / `close_maintenance`
inside `transactions.operation`, plus `run_open_maintenance` /
`run_close_maintenance` wrappers that commit before returning. Result fields and
business errors follow `sql/08_functions.sql`; reason normalization uses SQL
`btrim`. IDs, UUIDs and PostgreSQL integer ranges retain the existing typed
boundary contract.

Both operations lock the vehicle first; close then locks the maintenance row.
Reads after waiting refresh the ORM identity map. Keys are checked before and
after the wait. Cross-vehicle key collisions use the existing bounded whole
transaction retry and database unique constraints. Open receipts always describe
the original opening, even after closure. Close receipts retain saved readings.

The transaction and writes set local `app.actor_id` on the same connection.
PostgreSQL still owns odometer validation, indexes and audit. Existing audit
triggers record vehicle changes (maintenance itself has no audit trigger).
HTTP routes continue to call SQL; direct table privileges and API cutover remain
for a later stage. No schema or migration changes are required.

Scenario checks: manual lifecycle and SQL receipt comparison; 14% full rollback;
late vehicle failure after the job update; key replay and changed parameters;
two real connections with observed lock waits and stale cached rows; automatic
low-fuel return followed by maintenance closure and a new rental.

Validation uses the existing `/tmp/p2-orm-venv` and a temporary PostgreSQL 18.7
cluster. PostgreSQL 16 from the Docker test configuration was not exercised.
