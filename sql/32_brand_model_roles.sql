-- Reapply after SQL 13 and preceding feature ACL files.
DO $catalog$
DECLARE target_schema text := current_schema(); signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'save_brand(bigint,bigint,text)', 'save_model(bigint,bigint,bigint,text,text)',
        'get_catalog_entry(bigint,text,bigint)', 'delete_catalog_entry(bigint,text,bigint)',
        'list_catalog(bigint,text,text,bigint,text,integer,bigint,text)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER',target_schema,signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
                       target_schema,signature,target_schema);
        EXECUTE format('REVOKE ALL ON FUNCTION %I.%s FROM PUBLIC',target_schema,signature);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api',target_schema,signature);
    END LOOP;
END $catalog$;
