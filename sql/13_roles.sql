-- Выполнять владельцем объектов после migrate.py в транзакции, search_path=<схема>.
-- Групповая роль без LOGIN и пароля; LOGIN создаётся отдельно средством развёртывания.
DO $roles$
DECLARE
    target_schema text := current_schema();
    signature text;
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='carsharing_api') THEN
        CREATE ROLE carsharing_api NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOREPLICATION NOBYPASSRLS;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='carsharing_api' AND
        (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))
        OR EXISTS (SELECT FROM pg_auth_members WHERE member='carsharing_api'::regrole) THEN
        RAISE EXCEPTION 'carsharing_api must be an unprivileged NOLOGIN role without memberships';
    END IF;
    IF EXISTS (SELECT FROM pg_namespace WHERE oid=target_schema::regnamespace
               AND nspowner='carsharing_api'::regrole)
        OR EXISTS (SELECT FROM pg_class WHERE relnamespace=target_schema::regnamespace
               AND relowner='carsharing_api'::regrole)
        OR EXISTS (SELECT FROM pg_proc WHERE pronamespace=target_schema::regnamespace
                   AND proowner='carsharing_api'::regrole) THEN
        RAISE EXCEPTION 'API role must not own application objects';
    END IF;
    EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM PUBLIC', target_schema);
    EXECUTE format('REVOKE ALL ON SCHEMA %I FROM carsharing_api', target_schema);
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO carsharing_api', target_schema);
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM PUBLIC, carsharing_api', target_schema);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM PUBLIC, carsharing_api', target_schema);
    EXECUTE format('REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA %I FROM PUBLIC, carsharing_api', target_schema);
    -- pg_catalog первым, доверенная схема второй, pg_temp явно последним.
    -- PUBLIC и API не могут создавать объекты в доверенной схеме.
    FOREACH signature IN ARRAY ARRAY[
        'start_rental(bigint,bigint,bigint,bigint[],text,uuid)',
        'finish_rental(bigint,bigint,integer,smallint,uuid)',
        'retry_payment(bigint,bigint,uuid)',
        'open_maintenance(bigint,bigint,text,uuid)',
        'close_maintenance(bigint,bigint,integer,smallint,uuid)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER', target_schema, signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
                       target_schema, signature, target_schema);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api', target_schema, signature);
    END LOOP;
    -- Историю API фильтрует по actor_id из проверенного токена; роль общая для backend.
    EXECUTE format('GRANT SELECT ON %I.v_available_vehicles, %I.v_rental_details,
        %I.mv_monthly_revenue, %I.brands, %I.models, %I.tariffs, %I.services TO carsharing_api',
        target_schema,target_schema,target_schema,target_schema,target_schema,target_schema,target_schema);
    -- Действует для будущих объектов текущего владельца миграций в этой схеме.
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC', target_schema);
END $roles$;
