-- Report 9 from 06_analytics.sql: aggregate successful payments independently of services/attempts.
CREATE FUNCTION report_current_debts(p_actor_id bigint)
RETURNS TABLE (items jsonb)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    RETURN QUERY
    WITH paid AS (
        SELECT rental_id,sum(amount) AS amount FROM payments WHERE status='succeeded' GROUP BY rental_id
    ), debts AS (
        SELECT u.id,u.full_name,sum(r.price-coalesce(p.amount,0)) AS debt
        FROM rentals r JOIN users u ON u.id=r.user_id LEFT JOIN paid p ON p.rental_id=r.id
        WHERE r.status='completed' GROUP BY u.id HAVING sum(r.price-coalesce(p.amount,0))>0
    )
    SELECT coalesce(jsonb_agg(to_jsonb(d) ORDER BY d.debt DESC,d.id),'[]'::jsonb) FROM debts d;
END;
$$;
REVOKE ALL ON FUNCTION report_current_debts(bigint) FROM PUBLIC;
