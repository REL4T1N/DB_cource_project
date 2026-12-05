-- TB02: узкие операции аккаунтов. JWT проверяет доверенный backend.
-- SECURITY DEFINER и фиксированный путь устанавливает отдельный шаг SQL 16.
CREATE FUNCTION register_client(
    p_full_name text, p_birth_date date, p_phone text, p_email text, p_password_hash text
) RETURNS TABLE (id bigint, role text, verification_status text)
LANGUAGE plpgsql AS $$
DECLARE
    conflicting_constraint text;
BEGIN
    IF p_full_name IS NULL OR btrim(p_full_name) = '' THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_ACCOUNT', DETAIL='{"field":"full_name"}';
    END IF;
    IF p_birth_date IS NULL OR p_birth_date >= (clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_ACCOUNT', DETAIL='{"field":"birth_date"}';
    END IF;
    IF p_phone IS NULL OR p_phone !~ '^\+[1-9][0-9]{7,14}$' THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_ACCOUNT', DETAIL='{"field":"phone"}';
    END IF;
    IF p_email IS NULL OR btrim(p_email) = '' OR position('@' in p_email) < 2 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_ACCOUNT', DETAIL='{"field":"email"}';
    END IF;
    IF p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_ACCOUNT', DETAIL='{"field":"password"}';
    END IF;
    -- Роль, допуск и поля проверки не принимаются от вызывающей стороны.
    RETURN QUERY INSERT INTO users AS u
        (full_name,birth_date,phone,email,password_hash,role,verification_status)
        VALUES (btrim(p_full_name),p_birth_date,p_phone,lower(btrim(p_email)),p_password_hash,'client','pending')
        RETURNING u.id,u.role,u.verification_status;
EXCEPTION WHEN unique_violation THEN
    GET STACKED DIAGNOSTICS conflicting_constraint=CONSTRAINT_NAME;
    IF conflicting_constraint IN ('users_email_key','users_phone_key') THEN
        RAISE EXCEPTION USING MESSAGE='ACCOUNT_EXISTS';
    END IF;
    RAISE;
END;
$$;

-- Только backend получает хеш и использует его для локальной проверки пароля.
-- Ответ функции никогда не сериализуется целиком в HTTP.
CREATE FUNCTION find_account_credentials(p_email text)
RETURNS TABLE (id bigint, password_hash text)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    RETURN QUERY SELECT u.id,u.password_hash FROM users u
        WHERE u.email=lower(btrim(p_email));
END;
$$;

CREATE FUNCTION get_user_profile(p_user_id bigint)
RETURNS TABLE (
    id bigint, full_name text, birth_date date, phone text, email text, role text,
    verification_status text, review_version integer, review_submitted_at timestamptz,
    decision_by bigint, decision_at timestamptz, decision_reason text, rating numeric,
    has_driving_license boolean
)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    RETURN QUERY SELECT u.id,u.full_name,u.birth_date,u.phone,u.email,u.role,
        u.verification_status,u.review_version,u.review_submitted_at,u.decision_by,
        u.decision_at,u.decision_reason,u.rating,
        EXISTS(SELECT FROM driving_licenses d WHERE d.user_id=u.id)
        FROM users u WHERE u.id=p_user_id;
END;
$$;

REVOKE ALL ON FUNCTION register_client(text,date,text,text,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION find_account_credentials(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION get_user_profile(bigint) FROM PUBLIC;
