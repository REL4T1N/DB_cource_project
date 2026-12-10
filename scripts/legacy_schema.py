"""Historical identifiers for benchmark and tests awaiting phases 4/5.

The installer and readiness must not import this module.
"""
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
