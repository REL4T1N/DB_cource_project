-- Повторяемый шаг после ACL 13/14/16; применяется владельцем схемы.
DO $administration$
DECLARE target_schema text := current_schema();
BEGIN
    EXECUTE format('ALTER FUNCTION %I.provision_admin(text,date,text,text,text) SECURITY INVOKER', target_schema);
    EXECUTE format('ALTER FUNCTION %I.provision_admin(text,date,text,text,text)
        SET search_path = pg_catalog, %I, pg_temp', target_schema,target_schema);
    EXECUTE format('REVOKE ALL ON FUNCTION %I.provision_admin(text,date,text,text,text)
        FROM PUBLIC,carsharing_api', target_schema);

    EXECUTE format('ALTER FUNCTION %I.list_verifications(bigint,text,integer,bigint,text) SECURITY DEFINER', target_schema);
    EXECUTE format('ALTER FUNCTION %I.list_verifications(bigint,text,integer,bigint,text)
        SET search_path = pg_catalog, %I, pg_temp', target_schema,target_schema);
    EXECUTE format('REVOKE ALL ON FUNCTION %I.list_verifications(bigint,text,integer,bigint,text) FROM PUBLIC', target_schema);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %I.list_verifications(bigint,text,integer,bigint,text) TO carsharing_api', target_schema);
END $administration$;
