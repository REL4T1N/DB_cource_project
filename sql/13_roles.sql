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
    -- Историю API фильтрует по actor_id из проверенного токена; роль общая для backend.
    EXECUTE format('GRANT SELECT ON %I.v_available_vehicles, %I.v_rental_details,
        %I.mv_monthly_revenue, %I.brands, %I.models, %I.tariffs, %I.services TO carsharing_api',
        target_schema,target_schema,target_schema,target_schema,target_schema,target_schema,target_schema);
    -- Действует для будущих объектов текущего владельца миграций в этой схеме.
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC', target_schema);
END $roles$;
