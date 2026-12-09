-- Extend only the explicit user event allowlist; preserve the OLD/NEW whitelist.
CREATE OR REPLACE FUNCTION record_verification_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF nullif(current_setting('app.user_event',true),'') IN
        ('submit_license','decide_verification','block_client','unblock_client') THEN
        INSERT INTO audit_log(entity,entity_id,action,actor_id,old_row,new_row)
        VALUES ('users',NEW.id,'UPDATE',nullif(current_setting('app.actor_id',true),'')::bigint,
                verification_audit_state(OLD),verification_audit_state(NEW));
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION record_verification_audit() FROM PUBLIC;
REVOKE ALL ON FUNCTION set_client_block(bigint,bigint,integer,boolean,text) FROM PUBLIC;
DO $$ BEGIN
    EXECUTE format('ALTER FUNCTION %I.record_verification_audit() SET search_path=pg_catalog,%I,pg_temp',
                   current_schema(),current_schema());
    IF EXISTS(SELECT FROM pg_roles WHERE rolname='carsharing_api') THEN
        EXECUTE format('REVOKE ALL ON FUNCTION %I.set_client_block(bigint,bigint,integer,boolean,text)
                        FROM carsharing_api',current_schema());
    END IF;
END $$;
