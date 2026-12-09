-- Narrow event context: neither registration nor arbitrary operator UPDATE is audited.
-- Legacy blocking continues its explicit INSERT, without an event or double audit.
CREATE FUNCTION record_verification_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF nullif(current_setting('app.user_event',true),'') IN ('submit_license','decide_verification') THEN
        INSERT INTO audit_log(entity,entity_id,action,actor_id,old_row,new_row)
        VALUES ('users',NEW.id,'UPDATE',nullif(current_setting('app.actor_id',true),'')::bigint,
                verification_audit_state(OLD),verification_audit_state(NEW));
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION record_verification_audit() FROM PUBLIC;
DO $$ BEGIN
    EXECUTE format('ALTER FUNCTION %I.record_verification_audit() SET search_path=pg_catalog,%I,pg_temp',
                   current_schema(),current_schema());
END $$;
CREATE TRIGGER verification_user_audit AFTER UPDATE ON users
FOR EACH ROW EXECUTE FUNCTION record_verification_audit();

DO $$ DECLARE routine regprocedure; BEGIN
    FOR routine IN SELECT oid::regprocedure FROM pg_proc WHERE pronamespace=current_schema()::regnamespace
        AND proname IN ('submit_driving_license','decide_verification','get_verification_card','list_verifications')
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC',routine);
        IF EXISTS(SELECT FROM pg_roles WHERE rolname='carsharing_api') THEN
            EXECUTE format('REVOKE ALL ON FUNCTION %s FROM carsharing_api',routine);
        END IF;
    END LOOP;
END $$;
