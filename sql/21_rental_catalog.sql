-- Extend existing read models without changing the business function contracts.
CREATE VIEW v_available_vehicle_catalog AS
SELECT a.*, v.model_id, m.brand_id, v.fuel_type, v.kilometrage
FROM v_available_vehicles a JOIN vehicles v ON v.id=a.id JOIN models m ON m.id=v.model_id;

CREATE VIEW v_rental_cards AS
SELECT d.*, greatest(coalesce(d.price,0)-d.paid,0) AS debt,
       coalesce(p.items,'[]'::jsonb) AS payment_history
FROM v_rental_details d
LEFT JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object('id',p.id,'amount',p.amount,'status',p.status,
        'attempted_at',p.attempted_at) ORDER BY p.attempted_at,p.id) AS items
    FROM payments p WHERE p.rental_id=d.id
) p ON true;

-- Distinguish an absent vehicle from an unavailable vehicle without exposing the fleet.
CREATE FUNCTION available_vehicle_tariffs(p_actor_id bigint, p_vehicle_id bigint)
RETURNS TABLE (items jsonb)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id) THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF NOT EXISTS(SELECT FROM vehicles WHERE id=p_vehicle_id) THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"vehicle_id"}';
    END IF;
    RETURN QUERY SELECT coalesce((SELECT a.tariffs FROM v_available_vehicles a
                                  WHERE a.id=p_vehicle_id),'[]'::jsonb);
END;
$$;
REVOKE ALL ON FUNCTION available_vehicle_tariffs(bigint,bigint) FROM PUBLIC;
