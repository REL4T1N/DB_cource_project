-- Reapply after 13_roles.sql and all preceding feature ACL files.
DO $maintenance$
DECLARE target_schema text := current_schema(); signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'list_maintenance(bigint,text,bigint,text,integer,bigint,text)',
        'get_maintenance_card(bigint,bigint)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER',target_schema,signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
                       target_schema,signature,target_schema);
        EXECUTE format('REVOKE ALL ON FUNCTION %I.%s FROM PUBLIC',target_schema,signature);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api',target_schema,signature);
    END LOOP;
END $maintenance$;
