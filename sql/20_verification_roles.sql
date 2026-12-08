-- Последний повторяемый шаг ACL после 13/14/16/18.
DO $verifications$
DECLARE
    target_schema text := current_schema();
    signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'submit_driving_license(bigint,text,date,date,text[])',
        'get_verification_card(bigint,bigint)',
        'decide_verification(bigint,bigint,text,integer,text)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER',target_schema,signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
            target_schema,signature,target_schema);
        EXECUTE format('REVOKE ALL ON FUNCTION %I.%s FROM PUBLIC',target_schema,signature);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api',target_schema,signature);
    END LOOP;
    EXECUTE format('REVOKE ALL ON FUNCTION %I.verification_audit_state(%I.users) FROM PUBLIC,carsharing_api',
                   target_schema,target_schema);
END $verifications$;
