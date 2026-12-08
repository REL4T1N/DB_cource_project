-- Report 4 from 06_analytics.sql, using current successful payments rather than a cached MV.
CREATE FUNCTION report_monthly_revenue(p_actor_id bigint, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (items jsonb)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_from IS NULL OR p_to IS NULL OR NOT isfinite(p_from) OR NOT isfinite(p_to) OR p_from >= p_to THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"from"}';
    END IF;
    RETURN QUERY
    SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.month),'[]'::jsonb) FROM (
        SELECT date_trunc('month',attempted_at AT TIME ZONE 'Europe/Moscow')::date AS month,
               sum(amount) AS revenue
        FROM payments WHERE status='succeeded' AND attempted_at>=p_from AND attempted_at<p_to
        GROUP BY 1 ORDER BY 1
    ) r;
END;
$$;
REVOKE ALL ON FUNCTION report_monthly_revenue(bigint,timestamptz,timestamptz) FROM PUBLIC;
