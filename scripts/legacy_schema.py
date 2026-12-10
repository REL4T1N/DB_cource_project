"""Frozen 55/56 identifiers for transitional validation and historical consumers.

No SQL from this manifest is replayed by the current installer.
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

# Frozen final ACL identifier; no file is read during state validation.
LEGACY_ACL_VERSION = '56_backend_roles.sql'



LEGACY_REQUIRED = frozenset(MIGRATIONS) | {v for v, _ in FUNCTION_UPDATES} | {LEGACY_ACL_VERSION}
LEGACY_OPTIONAL_ACL = frozenset((
    '13_roles.sql', '14_runtime_roles.sql', '16_account_roles.sql',
    '18_administration_roles.sql', '20_verification_roles.sql',
    '22_rental_catalog_roles.sql', '24_revenue_report_roles.sql',
    '26_maintenance_roles.sql', '28_current_debts_roles.sql',
    '30_client_blocking_roles.sql', '32_brand_model_roles.sql',
    '34_vehicle_roles.sql', '36_offer_roles.sql', '38_promocode_roles.sql',
    '40_analytics_roles.sql', '42_operation_roles.sql',
    '44_backend_roles.sql', '46_backend_roles.sql', '48_backend_roles.sql',
    '50_backend_roles.sql', '52_backend_roles.sql', '54_backend_roles.sql',
))
