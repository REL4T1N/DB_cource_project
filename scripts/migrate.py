if __package__:
    from .db import SQL, run, transaction
else:
    from db import SQL, run, transaction


CUTOVER_VERSION = '55_retire_legacy_functions.sql'

MIGRATIONS = (
    "01_schema.sql", "02_constraints.sql", "05_migration.sql", "07_views.sql",
    "08_functions.sql", "09_triggers.sql", "10_audit.sql", "11_indexes.sql",
    "15_accounts.sql",
    "17_administration.sql",
    "19_verifications.sql",
    "21_rental_catalog.sql",
    "23_revenue_report.sql",
    "25_maintenance_reading.sql",
    "27_current_debts.sql",
    "29_client_blocking.sql",
    "31_brand_model_crud.sql",
    "33_vehicle_crud.sql",
    "35_offer_crud.sql",
    "37_promocodes.sql",
    "39_analytics_reports.sql",
    "41_operation_views.sql",
    "43_orm_accounts.sql",
    "45_verification_audit.sql",
    "47_client_blocking_orm.sql",
    "49_fleet_orm.sql",
    "51_offers_orm.sql",
    "53_operation_reads_orm.sql",
    CUTOVER_VERSION,
)


FUNCTION_UPDATES = (
    ("08_functions.sql:start_rental_v1", "08_functions.sql"),
    ("08_functions.sql:finish_payment_maintenance_v1", "08_functions.sql"),
)

# Current ACL snapshot is applied by managed deployment, after schema migrations.
ACL_VERSION = '56_backend_roles.sql'


def migrate():
    lock = "SELECT pg_advisory_xact_lock(7812510601);"
    steps = [lock, """DO $$ BEGIN
        IF to_regclass('schema_migrations') IS NULL AND to_regclass('users') IS NOT NULL THEN
            RAISE EXCEPTION 'Missing migration history; restore the ledger from backup';
        END IF;
    END $$;""", """CREATE TABLE IF NOT EXISTS schema_migrations (
        version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT current_timestamp);"""]
    # Обновления функций применяются отдельно от уже установленных миграций, сохраняя данные.
    versions = [(filename, filename) for filename in MIGRATIONS]
    # Historical 08 updates precede the cutover that revokes their ACL.
    index = MIGRATIONS.index("08_functions.sql") + 1
    versions[index:index] = FUNCTION_UPDATES
    # Freeze the protected prefix: later migrations must remain installable.
    cutover_end = versions.index((CUTOVER_VERSION, CUTOVER_VERSION)) + 1
    required = ','.join("'" + version + "'" for version, _ in versions[:cutover_end])
    steps.append(f"""DO $$ BEGIN
        IF EXISTS (SELECT FROM schema_migrations WHERE version IN
                   ('55_retire_legacy_functions.sql','56_backend_roles.sql'))
            OR EXISTS (SELECT FROM pg_constraint WHERE conrelid=to_regclass('users')
                       AND conname='orm_cutover_55') THEN
            IF EXISTS (SELECT FROM unnest(ARRAY[{required}]) AS v(version)
                       WHERE NOT EXISTS (SELECT FROM schema_migrations m WHERE m.version=v.version)) THEN
                RAISE EXCEPTION 'Incomplete post-cutover migration history; restore the ledger from backup';
            END IF;
        END IF;
    END $$;""")
    for version, filename in versions:
        # A damaged ledger must never reinstall retired functions after cutover.
        if filename == "08_functions.sql":
            steps.append(f"""DO $$ BEGIN
                IF EXISTS (SELECT FROM schema_migrations WHERE version='41_operation_views.sql')
                    AND NOT EXISTS (SELECT FROM schema_migrations WHERE version='{version}') THEN
                    RAISE EXCEPTION 'Incomplete pre-cutover migration history';
                END IF;
            END $$;""")
        steps += [f"SELECT NOT EXISTS(SELECT FROM schema_migrations WHERE version='{version}') AS pending \\gset",
                  "\\if :pending", (SQL / filename).read_text(encoding="utf-8"),
                  f"INSERT INTO schema_migrations(version) VALUES ('{version}');", "\\endif"]
    run(transaction("\n".join(steps)))


if __name__ == "__main__":
    migrate()
    print("Schema is up to date.")
