-- Reapply after 13_roles.sql and all preceding feature ACL files.
DO $debts$
DECLARE target_schema text := current_schema();
BEGIN
    EXECUTE format('ALTER FUNCTION %I.report_current_debts(bigint) SECURITY DEFINER',target_schema);
    EXECUTE format('ALTER FUNCTION %I.report_current_debts(bigint) SET search_path = pg_catalog, %I, pg_temp',
                   target_schema,target_schema);
    EXECUTE format('REVOKE ALL ON FUNCTION %I.report_current_debts(bigint) FROM PUBLIC',target_schema);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %I.report_current_debts(bigint) TO carsharing_api',target_schema);
END $debts$;
