-- TB03: привилегированное создание администратора и чтение очереди проверок.
-- provision_admin остаётся SECURITY INVOKER, без EXECUTE для API/PUBLIC.
CREATE FUNCTION provision_admin(
    p_full_name text, p_birth_date date, p_phone text, p_email text, p_password_hash text
) RETURNS TABLE (id bigint, created boolean)
LANGUAGE plpgsql AS $$
DECLARE
    conflicting_constraint text;
    existing_user users%ROWTYPE;
BEGIN
    IF p_full_name IS NULL OR btrim(p_full_name)='' OR p_birth_date IS NULL
        OR p_birth_date >= (clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date
        OR p_phone IS NULL OR p_phone !~ '^\+[1-9][0-9]{7,14}$'
        OR p_email IS NULL OR position('@' in btrim(p_email)) < 2
        OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_ACCOUNT';
    END IF;
    RETURN QUERY INSERT INTO users AS u
        (full_name,birth_date,phone,email,password_hash,role,verification_status)
        VALUES (btrim(p_full_name),p_birth_date,p_phone,lower(btrim(p_email)),p_password_hash,'admin',NULL)
        RETURNING u.id,true;
EXCEPTION WHEN unique_violation THEN
    GET STACKED DIAGNOSTICS conflicting_constraint=CONSTRAINT_NAME;
    IF conflicting_constraint NOT IN ('users_email_key','users_phone_key') THEN
        RAISE;
    END IF;
    -- После ожидания конкурирующей вставки перечитать запись; ничего не обновлять.
    SELECT u.* INTO existing_user FROM users u WHERE u.email=lower(btrim(p_email)) FOR UPDATE;
    IF FOUND AND existing_user.role='admin' AND existing_user.phone=p_phone THEN
        RETURN QUERY SELECT existing_user.id,false;
        RETURN;
    END IF;
    RAISE EXCEPTION USING MESSAGE='ACCOUNT_EXISTS';
END;
$$;

CREATE FUNCTION list_verifications(
    p_actor_id bigint, p_status text, p_limit integer, p_offset bigint, p_sort text
) RETURNS TABLE (items jsonb, total bigint)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users u WHERE u.id=p_actor_id AND u.role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_status IS NULL OR p_status NOT IN ('pending','verified','rejected','blocked') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"status"}';
    END IF;
    IF p_limit IS NULL OR p_limit < 1 OR p_limit > 100 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"limit"}';
    END IF;
    IF p_offset IS NULL OR p_offset < 0 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"offset"}';
    END IF;
    IF p_sort IS NULL OR p_sort NOT IN ('id','-id','review_submitted_at','-review_submitted_at') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"sort"}';
    END IF;
    RETURN QUERY
    WITH eligible AS MATERIALIZED (
        SELECT u.id,u.full_name,u.birth_date,u.verification_status,u.review_version,u.review_submitted_at
        FROM users u WHERE u.role='client' AND u.verification_status=p_status
            AND u.review_submitted_at IS NOT NULL
            AND EXISTS(SELECT FROM driving_licenses d WHERE d.user_id=u.id)
    ), ordered AS (
        SELECT e.*,row_number() OVER (ORDER BY
            CASE WHEN p_sort='id' THEN e.id END ASC,
            CASE WHEN p_sort='-id' THEN e.id END DESC,
            CASE WHEN p_sort='review_submitted_at' THEN e.review_submitted_at END ASC,
            CASE WHEN p_sort='-review_submitted_at' THEN e.review_submitted_at END DESC,
            e.id ASC) AS position
        FROM eligible e
    ), page AS (
        SELECT * FROM ordered ORDER BY position LIMIT p_limit OFFSET p_offset
    )
    SELECT coalesce(jsonb_agg(to_jsonb(p)-'position' ORDER BY p.position),'[]'::jsonb),
        (SELECT count(*) FROM eligible) FROM page p;
END;
$$;

REVOKE ALL ON FUNCTION provision_admin(text,date,text,text,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION list_verifications(bigint,text,integer,bigint,text) FROM PUBLIC;
