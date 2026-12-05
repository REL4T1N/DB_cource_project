-- Reapply after SQL 13 and preceding feature ACL files.
DO $fleet$
DECLARE target_schema text := current_schema(); signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'create_vehicle(bigint,bigint,text,text,integer,text,integer,integer,timestamptz)',
        'patch_vehicle(bigint,bigint,bigint,text,text,integer,text)', 'delete_vehicle(bigint,bigint)',
        'get_vehicle_card(bigint,bigint)', 'list_vehicles(bigint,bigint,bigint,text,text,integer,bigint,text)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER',target_schema,signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
                       target_schema,signature,target_schema);
        EXECUTE format('REVOKE ALL ON FUNCTION %I.%s FROM PUBLIC',target_schema,signature);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api',target_schema,signature);
    END LOOP;
END $fleet$;
