from db import SQL, run, transaction


MIGRATIONS = (
    "01_schema.sql", "02_constraints.sql", "05_migration.sql", "07_views.sql",
    "08_functions.sql", "09_triggers.sql", "10_audit.sql",
)


FUNCTION_UPDATES = (("08_functions.sql:start_rental_v1", "08_functions.sql"),)


def migrate():
    lock = "SELECT pg_advisory_xact_lock(7812510601);"
    steps = [lock, """CREATE TABLE IF NOT EXISTS schema_migrations (
        version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT current_timestamp);"""]
    # Version 08 was already deployed before start_rental existed. Reapply its
    # replaceable functions once, with a separate ledger entry, without DDL/data replay.
    versions = [(filename, filename) for filename in MIGRATIONS]
    versions.extend(FUNCTION_UPDATES)
    for version, filename in versions:
        steps += [f"SELECT NOT EXISTS(SELECT FROM schema_migrations WHERE version='{version}') AS pending \\gset",
                  "\\if :pending", (SQL / filename).read_text(encoding="utf-8"),
                  f"INSERT INTO schema_migrations(version) VALUES ('{version}');", "\\endif"]
    run(transaction("\n".join(steps)))


if __name__ == "__main__":
    migrate()
    print("Schema is up to date.")
