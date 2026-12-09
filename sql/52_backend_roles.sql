-- ACL snapshot v52, requires schema 51. Historical ACL files are no longer replayed.
-- Выполнять владельцем объектов после migrate.py в транзакции, search_path=<схема>.
-- Групповая роль без LOGIN и пароля; LOGIN создаётся отдельно средством развёртывания.
DO $roles$
DECLARE
    target_schema text := current_schema();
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

ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
GRANT SELECT (version) ON schema_migrations TO carsharing_api;
-- Explicit remaining SQL entry points. Future ACL versions remove retired
-- signatures here, without executing historical GRANT/ALTER against them.
DO $entrypoints$
DECLARE target_schema text := current_schema(); signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'report_monthly_revenue(bigint,timestamptz,timestamptz)',
        'list_maintenance(bigint,text,bigint,text,integer,bigint,text)',
        'get_maintenance_card(bigint,bigint)',
        'report_current_debts(bigint)',
        'report_analytics(bigint,integer,timestamptz,timestamptz,bigint)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER', target_schema, signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
                       target_schema, signature, target_schema);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api', target_schema, signature);
    END LOOP;
END $entrypoints$;

GRANT SELECT ON v_available_vehicle_catalog, v_rental_cards TO carsharing_api;
-- Identity defaults need no sequence ACL. Neither registration nor backend
-- credentials can supply role/status/rating or change existing users.
GRANT SELECT ON users TO carsharing_api;
GRANT SELECT (user_id) ON driving_licenses TO carsharing_api;
GRANT INSERT (full_name, birth_date, phone, email, password_hash) ON users TO carsharing_api;
-- Existing rental/payment/maintenance rights are preserved by this snapshot.
GRANT SELECT, UPDATE(lock_only) ON lock_users, lock_driving_licenses,
    lock_license_categories, lock_models, lock_tariffs, lock_services, lock_promocodes
    TO carsharing_api;

GRANT SELECT ON rentals, rental_services, payments, maintenance, user_promocodes,
    payment_simulator_config TO carsharing_api;
GRANT SELECT (id, model_id, fuel_level, kilometrage, status),
    UPDATE (fuel_level, kilometrage, status) ON vehicles TO carsharing_api;
GRANT INSERT (user_id, vehicle_id, tariff_id, start_time, status, start_km, start_fuel,
    billing_mode, unit_rate, discount_pct, start_key, start_payload,
    end_time, end_km, end_fuel, distance_km, price, finish_key, finish_payload),
    UPDATE (status, end_time, end_km, end_fuel, distance_km, price, finish_key, finish_payload)
    ON rentals TO carsharing_api;
GRANT INSERT (rental_id, service_id, unit_price) ON rental_services TO carsharing_api;
GRANT INSERT (rental_id, amount, status, attempted_at, request_key) ON payments TO carsharing_api;
GRANT UPDATE (rental_id, used_at) ON user_promocodes TO carsharing_api;
GRANT INSERT (vehicle_id, opened_by, closed_by, source_rental_id, origin, reason, opened_at,
    closed_at, open_key, close_key, close_km, close_fuel),
    UPDATE (closed_by, closed_at, close_key, close_km, close_fuel) ON maintenance TO carsharing_api;

GRANT SELECT ON driving_licenses TO carsharing_api;
GRANT INSERT (user_id,driving_license_id,issue_date,expiration_date),
      UPDATE (driving_license_id,issue_date,expiration_date) ON driving_licenses TO carsharing_api;
GRANT SELECT, INSERT, DELETE, UPDATE(category) ON license_categories TO carsharing_api;
GRANT UPDATE (verification_status, review_version, review_submitted_at, decision_by,
              decision_at, decision_reason) ON users TO carsharing_api;

GRANT SELECT, DELETE ON brands, models, vehicles TO carsharing_api;
GRANT INSERT (name), UPDATE (name) ON brands TO carsharing_api;
GRANT INSERT (brand_id,name,category), UPDATE (brand_id,name,category) ON models TO carsharing_api;
GRANT INSERT (model_id,license_plate_number,vin,manufacture_year,fuel_type,fuel_level,
              kilometrage,status,commissioned_at),
      UPDATE (model_id,license_plate_number,vin,manufacture_year,fuel_type) ON vehicles TO carsharing_api;

GRANT SELECT, DELETE ON tariffs, services, promocodes TO carsharing_api;
GRANT INSERT (name,billing_mode,unit_rate,enabled), UPDATE (name,billing_mode,unit_rate,enabled)
    ON tariffs TO carsharing_api;
GRANT INSERT (name,price,enabled), UPDATE (name,price,enabled) ON services TO carsharing_api;
GRANT INSERT (code,percent,valid_from,valid_until,enabled),
      UPDATE (code,percent,valid_from,valid_until,enabled) ON promocodes TO carsharing_api;
GRANT INSERT (user_id,promocode_id,assigned_at) ON user_promocodes TO carsharing_api;
-- SELECT FOR UPDATE / KEY SHARE on users and promos needs a column UPDATE grant.
-- User UPDATE rights are already restricted above; assigned_at stays immutable.

