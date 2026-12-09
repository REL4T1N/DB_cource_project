-- FOR UPDATE / SHARE requires UPDATE on at least one column of the relation.
-- Only the computed lock_only column receives UPDATE. PostgreSQL rejects
-- assignments to it. Locks on these simple views reach the underlying rows.
CREATE VIEW lock_users AS
    SELECT id, role, birth_date, verification_status, true AS lock_only FROM users;
CREATE VIEW lock_driving_licenses AS
    SELECT id, user_id, issue_date, expiration_date, true AS lock_only FROM driving_licenses;
CREATE VIEW lock_license_categories AS
    SELECT license_id, category, true AS lock_only FROM license_categories;
CREATE VIEW lock_models AS
    SELECT id, category, true AS lock_only FROM models;
CREATE VIEW lock_tariffs AS
    SELECT id, enabled, billing_mode, unit_rate, true AS lock_only FROM tariffs;
CREATE VIEW lock_services AS
    SELECT id, enabled, price, true AS lock_only FROM services;
CREATE VIEW lock_promocodes AS
    SELECT id, code, enabled, percent, valid_from, valid_until, true AS lock_only FROM promocodes;

-- Only existing audit triggers may invoke this function under owner rights.
REVOKE ALL ON FUNCTION record_entity_audit() FROM PUBLIC;
ALTER FUNCTION record_entity_audit() SECURITY DEFINER;

-- Applies on standalone schema upgrade as well as managed deployments.
DO $$
DECLARE routine regprocedure;
BEGIN
    FOR routine IN SELECT oid::regprocedure FROM pg_proc
        WHERE pronamespace = current_schema()::regnamespace
          AND proname IN ('start_rental','finish_rental','retry_payment','open_maintenance',
                          'close_maintenance','calculate_price','simulate_payment')
    LOOP
        EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', routine);
        IF EXISTS (SELECT FROM pg_roles WHERE rolname='carsharing_api') THEN
            EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM carsharing_api', routine);
        END IF;
    END LOOP;
END $$;
