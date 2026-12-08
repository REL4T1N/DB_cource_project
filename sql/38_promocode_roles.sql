-- Reapply after SQL 13 and preceding feature ACL files.
DO $fleet$
DECLARE target_schema text := current_schema(); signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'save_promocode(bigint,bigint,text,numeric,timestamptz,timestamptz,boolean)',
        'promocode_card(bigint,bigint,boolean)', 'assign_promocode(bigint,bigint,bigint)',
        'list_promocodes(bigint,boolean,text,boolean,integer,bigint,text)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER',target_schema,signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
                       target_schema,signature,target_schema);
        EXECUTE format('REVOKE ALL ON FUNCTION %I.%s FROM PUBLIC',target_schema,signature);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api',target_schema,signature);
    END LOOP;
END $fleet$;
