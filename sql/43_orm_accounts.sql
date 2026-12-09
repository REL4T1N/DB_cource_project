-- Phase 1 cutover. Keep definitions for historical tests and SQL callers;
-- HTTP/CLI accounts now use ORM. Nested SECURITY DEFINER scenarios execute
-- get_user_profile as their owner and do not need an API EXECUTE grant.
DO $accounts$
DECLARE routine regprocedure; target_schema text := current_schema();
BEGIN
    FOR routine IN SELECT oid::regprocedure FROM pg_proc
        WHERE pronamespace=target_schema::regnamespace
          AND proname IN ('register_client','find_account_credentials','get_user_profile','provision_admin')
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', routine);
        IF EXISTS (SELECT FROM pg_roles WHERE rolname='carsharing_api') THEN
            EXECUTE format('REVOKE ALL ON FUNCTION %s FROM carsharing_api', routine);
        END IF;
        EXECUTE format('ALTER FUNCTION %s SET search_path = pg_catalog, %I, pg_temp',
                       routine, target_schema);
    END LOOP;
END $accounts$;
