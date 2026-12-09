-- Reapply last, as schema owner after 13..40. Identity inserts need no sequence ACL.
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

INSERT INTO schema_migrations(version) VALUES ('42_operation_roles.sql') ON CONFLICT DO NOTHING;
