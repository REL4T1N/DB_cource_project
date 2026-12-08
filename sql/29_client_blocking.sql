-- Block/unblock share the client row lock used by rental and document operations.
CREATE FUNCTION set_client_block(p_actor_id bigint,p_user_id bigint,p_expected_version integer,
                                 p_blocked boolean,p_reason text)
RETURNS TABLE (profile jsonb)
LANGUAGE plpgsql AS $$
DECLARE
    before_user users%ROWTYPE;
    after_user users%ROWTYPE;
    changed_at timestamptz;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    SELECT u.* INTO before_user FROM users u WHERE u.id=p_user_id FOR UPDATE;
    IF NOT FOUND OR before_user.role<>'client' THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND';
    END IF;
    -- Refresh the actor's role after waiting for the client, as in decide_verification.
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_expected_version IS NULL OR p_expected_version<0 OR p_blocked IS NULL
        OR (p_blocked AND nullif(btrim(p_reason),'') IS NULL)
        OR (NOT p_blocked AND p_reason IS NOT NULL) THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_REVIEW';
    END IF;
    IF before_user.review_version<>p_expected_version
        OR (p_blocked AND before_user.verification_status NOT IN ('pending','verified','rejected'))
        OR (NOT p_blocked AND before_user.verification_status<>'blocked') THEN
        RAISE EXCEPTION USING MESSAGE='REVIEW_CHANGED';
    END IF;
    changed_at := clock_timestamp();
    PERFORM set_config('app.actor_id',p_actor_id::text,true);
    UPDATE users u SET
        verification_status=CASE WHEN p_blocked THEN 'blocked' ELSE 'pending' END,
        review_version=u.review_version+1,
        review_submitted_at=CASE WHEN p_blocked THEN before_user.review_submitted_at
            WHEN EXISTS(SELECT FROM driving_licenses WHERE user_id=p_user_id) THEN changed_at ELSE NULL END,
        decision_by=CASE WHEN p_blocked THEN p_actor_id ELSE NULL END,
        decision_at=CASE WHEN p_blocked THEN changed_at ELSE NULL END,
        decision_reason=CASE WHEN p_blocked THEN btrim(p_reason) ELSE NULL END
        WHERE u.id=p_user_id RETURNING u.* INTO after_user;
    INSERT INTO audit_log(entity,entity_id,action,actor_id,old_row,new_row)
        VALUES('users',p_user_id,'UPDATE',p_actor_id,
               verification_audit_state(before_user),verification_audit_state(after_user));
    RETURN QUERY SELECT to_jsonb(p) FROM get_user_profile(p_user_id) p;
END;
$$;
REVOKE ALL ON FUNCTION set_client_block(bigint,bigint,integer,boolean,text) FROM PUBLIC;
