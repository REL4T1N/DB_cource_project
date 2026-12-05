-- TB04: документы, версия заявки, решение и аудит допуска в существующем журнале.
ALTER TABLE audit_log DROP CONSTRAINT audit_log_entity_check;
ALTER TABLE audit_log ADD CONSTRAINT audit_log_entity_check
    CHECK (entity IN ('rentals','vehicles','users'));

-- Только фиксированные поля. Свободный текст причины может содержать секреты,
-- поэтому в журнале сохраняется его наличие; сам текст доступен через профиль.
CREATE FUNCTION verification_audit_state(p_user users) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('id',(p_user).id,
        'verification_status',(p_user).verification_status,'review_version',(p_user).review_version,
        'review_submitted_at',(p_user).review_submitted_at,'decision_by',(p_user).decision_by,
        'decision_at',(p_user).decision_at,'decision_reason_present',(p_user).decision_reason IS NOT NULL);
$$;

CREATE FUNCTION submit_driving_license(
    p_actor_id bigint, p_number text, p_issue_date date, p_expiration_date date, p_categories text[]
) RETURNS TABLE (profile jsonb)
LANGUAGE plpgsql AS $$
DECLARE
    before_user users%ROWTYPE;
    after_user users%ROWTYPE;
    document driving_licenses%ROWTYPE;
    categories text[];
    previous_categories text[];
    moscow_today date;
    conflicting_constraint text;
BEGIN
    -- Тот же первый замок, что в start_rental/finish_rental.
    SELECT u.* INTO before_user FROM users u WHERE u.id=p_actor_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
    IF before_user.role <> 'client' THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
    IF before_user.verification_status='blocked' THEN
        RAISE EXCEPTION USING MESSAGE='DRIVER_NOT_ELIGIBLE';
    END IF;
    IF EXISTS(SELECT FROM rentals r WHERE r.user_id=p_actor_id AND r.status='active') THEN
        RAISE EXCEPTION USING MESSAGE='ACTIVE_RENTAL';
    END IF;
    SELECT d.* INTO document FROM driving_licenses d WHERE d.user_id=p_actor_id FOR UPDATE;
    PERFORM c.category FROM license_categories c WHERE c.license_id=document.id ORDER BY c.category FOR UPDATE;
    moscow_today := (clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date;
    IF p_number IS NULL OR btrim(p_number)='' THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_LICENSE', DETAIL='{"field":"driving_license_id"}';
    END IF;
    IF p_issue_date IS NULL OR p_expiration_date IS NULL OR p_expiration_date <= p_issue_date
        OR NOT (moscow_today BETWEEN p_issue_date AND p_expiration_date) THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_LICENSE', DETAIL='{"field":"expiration_date"}';
    END IF;
    IF p_categories IS NULL OR cardinality(p_categories)=0 OR coalesce(array_ndims(p_categories),1)<>1 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_LICENSE', DETAIL='{"field":"categories"}';
    END IF;
    IF array_position(p_categories,NULL) IS NOT NULL
        OR EXISTS(SELECT FROM unnest(p_categories) c WHERE c !~ '^[A-Z][A-Z0-9]*$')
        OR cardinality(p_categories)<>(SELECT count(DISTINCT c) FROM unnest(p_categories) c) THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_LICENSE', DETAIL='{"field":"categories"}';
    END IF;
    SELECT array_agg(c ORDER BY c) INTO categories FROM unnest(p_categories) c;
    SELECT coalesce(array_agg(c.category ORDER BY c.category),'{}'::text[]) INTO previous_categories
        FROM license_categories c WHERE c.license_id=document.id;
    IF document.id IS NOT NULL AND document.driving_license_id=btrim(p_number)
        AND document.issue_date=p_issue_date AND document.expiration_date=p_expiration_date
        AND previous_categories=categories THEN
        RETURN QUERY SELECT to_jsonb(p) FROM get_user_profile(p_actor_id) p;
        RETURN;
    END IF;
    PERFORM set_config('app.actor_id',p_actor_id::text,true);
    INSERT INTO driving_licenses AS d(user_id,driving_license_id,issue_date,expiration_date)
        VALUES(p_actor_id,btrim(p_number),p_issue_date,p_expiration_date)
        ON CONFLICT(user_id) DO UPDATE SET driving_license_id=EXCLUDED.driving_license_id,
            issue_date=EXCLUDED.issue_date,expiration_date=EXCLUDED.expiration_date
        RETURNING d.* INTO document;
    DELETE FROM license_categories c WHERE c.license_id=document.id;
    INSERT INTO license_categories(license_id,category) SELECT document.id,c FROM unnest(categories) c;
    UPDATE users u SET verification_status='pending',review_version=u.review_version+1,
        review_submitted_at=clock_timestamp(),decision_by=NULL,decision_at=NULL,decision_reason=NULL
        WHERE u.id=p_actor_id RETURNING u.* INTO after_user;
    INSERT INTO audit_log(entity,entity_id,action,actor_id,old_row,new_row)
        VALUES('users',p_actor_id,'UPDATE',p_actor_id,
               verification_audit_state(before_user),verification_audit_state(after_user));
    RETURN QUERY SELECT to_jsonb(p) FROM get_user_profile(p_actor_id) p;
EXCEPTION WHEN unique_violation THEN
    GET STACKED DIAGNOSTICS conflicting_constraint=CONSTRAINT_NAME;
    IF conflicting_constraint='driving_licenses_driving_license_id_key' THEN
        RAISE EXCEPTION USING MESSAGE='LICENSE_ALREADY_USED', DETAIL='{"field":"driving_license_id"}';
    END IF;
    RAISE;
END;
$$;

CREATE FUNCTION get_verification_card(p_actor_id bigint,p_user_id bigint)
RETURNS TABLE (card jsonb) LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users u WHERE u.id=p_actor_id AND u.role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    RETURN QUERY SELECT jsonb_build_object('id',u.id,'full_name',u.full_name,'birth_date',u.birth_date,
        'phone',u.phone,'email',u.email,'verification_status',u.verification_status,
        'review_version',u.review_version,'review_submitted_at',u.review_submitted_at,
        'decision_by',u.decision_by,'decision_at',u.decision_at,'decision_reason',u.decision_reason,
        'driving_license',jsonb_build_object('driving_license_id',d.driving_license_id,
            'issue_date',d.issue_date,'expiration_date',d.expiration_date,
            'categories',coalesce((SELECT jsonb_agg(c.category ORDER BY c.category)
                FROM license_categories c WHERE c.license_id=d.id),'[]'::jsonb)))
        FROM users u JOIN driving_licenses d ON d.user_id=u.id
        WHERE u.id=p_user_id AND u.role='client' AND u.review_submitted_at IS NOT NULL;
    IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
END;
$$;

CREATE FUNCTION decide_verification(
    p_actor_id bigint,p_user_id bigint,p_decision text,p_expected_version integer,p_reason text
) RETURNS TABLE (profile jsonb) LANGUAGE plpgsql AS $$
DECLARE
    before_user users%ROWTYPE;
    after_user users%ROWTYPE;
    document driving_licenses%ROWTYPE;
    decided_at timestamptz;
    moscow_today date;
BEGIN
    IF NOT EXISTS(SELECT FROM users u WHERE u.id=p_actor_id AND u.role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    SELECT u.* INTO before_user FROM users u WHERE u.id=p_user_id FOR UPDATE;
    IF NOT FOUND OR before_user.role <> 'client' THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND';
    END IF;
    -- Роль перечитывается после ожидания клиента, как и изменяемое состояние заявки.
    IF NOT EXISTS(SELECT FROM users u WHERE u.id=p_actor_id AND u.role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_expected_version IS NULL OR p_expected_version < 0 OR p_decision IS NULL
        OR p_decision NOT IN ('approve','reject')
        OR (p_decision='reject' AND nullif(btrim(p_reason),'') IS NULL) THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_REVIEW';
    END IF;
    IF before_user.verification_status <> 'pending' OR before_user.review_version<>p_expected_version
        OR before_user.review_submitted_at IS NULL THEN
        RAISE EXCEPTION USING MESSAGE='REVIEW_CHANGED';
    END IF;
    SELECT d.* INTO document FROM driving_licenses d WHERE d.user_id=p_user_id FOR SHARE;
    PERFORM c.category FROM license_categories c WHERE c.license_id=document.id ORDER BY c.category FOR SHARE;
    decided_at := clock_timestamp();
    moscow_today := (decided_at AT TIME ZONE 'Europe/Moscow')::date;
    IF p_decision='approve' AND (document.id IS NULL
        OR before_user.birth_date > (moscow_today-interval '18 years')::date
        OR NOT (moscow_today BETWEEN document.issue_date AND document.expiration_date)
        OR document.expiration_date <= document.issue_date
        OR NOT EXISTS(SELECT FROM license_categories c WHERE c.license_id=document.id)) THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_LICENSE';
    END IF;
    PERFORM set_config('app.actor_id',p_actor_id::text,true);
    UPDATE users u SET verification_status=CASE p_decision WHEN 'approve' THEN 'verified' ELSE 'rejected' END,
        review_version=u.review_version+1,decision_by=p_actor_id,decision_at=decided_at,
        decision_reason=nullif(btrim(p_reason),'') WHERE u.id=p_user_id RETURNING u.* INTO after_user;
    INSERT INTO audit_log(entity,entity_id,action,actor_id,old_row,new_row)
        VALUES('users',p_user_id,'UPDATE',p_actor_id,
               verification_audit_state(before_user),verification_audit_state(after_user));
    RETURN QUERY SELECT to_jsonb(p) FROM get_user_profile(p_user_id) p;
END;
$$;

REVOKE ALL ON FUNCTION verification_audit_state(users) FROM PUBLIC;
REVOKE ALL ON FUNCTION submit_driving_license(bigint,text,date,date,text[]) FROM PUBLIC;
REVOKE ALL ON FUNCTION get_verification_card(bigint,bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION decide_verification(bigint,bigint,text,integer,text) FROM PUBLIC;
