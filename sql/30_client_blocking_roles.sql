-- Reapply after 13_roles.sql and all preceding feature ACL files.
DO $blocking$
DECLARE target_schema text := current_schema();
BEGIN
    EXECUTE format('ALTER FUNCTION %I.set_client_block(bigint,bigint,integer,boolean,text) SECURITY DEFINER',target_schema);
    EXECUTE format('ALTER FUNCTION %I.set_client_block(bigint,bigint,integer,boolean,text) SET search_path = pg_catalog, %I, pg_temp',
                   target_schema,target_schema);
    EXECUTE format('REVOKE ALL ON FUNCTION %I.set_client_block(bigint,bigint,integer,boolean,text) FROM PUBLIC',target_schema);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %I.set_client_block(bigint,bigint,integer,boolean,text) TO carsharing_api',target_schema);
END $blocking$;
