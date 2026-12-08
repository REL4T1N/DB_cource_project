-- Reapply after 13_roles.sql and all preceding feature ACL files.
DO $catalog$
DECLARE target_schema text := current_schema();
BEGIN
    EXECUTE format('GRANT SELECT ON %I.v_available_vehicle_catalog, %I.v_rental_cards TO carsharing_api',
                   target_schema,target_schema);
    EXECUTE format('ALTER FUNCTION %I.available_vehicle_tariffs(bigint,bigint) SECURITY DEFINER',target_schema);
    EXECUTE format('ALTER FUNCTION %I.available_vehicle_tariffs(bigint,bigint) SET search_path = pg_catalog, %I, pg_temp',
                   target_schema,target_schema);
    EXECUTE format('REVOKE ALL ON FUNCTION %I.available_vehicle_tariffs(bigint,bigint) FROM PUBLIC',target_schema);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %I.available_vehicle_tariffs(bigint,bigint) TO carsharing_api',target_schema);
END $catalog$;
