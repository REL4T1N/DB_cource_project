-- Повторяемый шаг ACL после SQL 13 и 14, от владельца объектов.
-- Не выдаёт прямые права на users/права/последовательности/аудит.
DO $accounts$
DECLARE
    target_schema text := current_schema();
    signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'register_client(text,date,text,text,text)',
        'find_account_credentials(text)',
        'get_user_profile(bigint)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER', target_schema, signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
            target_schema, signature, target_schema);
        EXECUTE format('REVOKE ALL ON FUNCTION %I.%s FROM PUBLIC', target_schema, signature);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api', target_schema, signature);
    END LOOP;
END $accounts$;
