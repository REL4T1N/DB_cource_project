-- Explicit read model excludes operation keys. The API reads it only through checked functions.
CREATE VIEW v_maintenance_details AS
SELECT m.id,m.vehicle_id,m.source_rental_id,m.origin,m.reason,m.opened_by,m.closed_by,
       m.opened_at,m.closed_at,m.close_km,m.close_fuel,
       CASE WHEN m.closed_at IS NULL THEN 'open' ELSE 'closed' END AS state,
       v.license_plate_number,v.status AS vehicle_status,v.kilometrage,v.fuel_level
FROM maintenance m JOIN vehicles v ON v.id=m.vehicle_id;

CREATE FUNCTION list_maintenance(p_actor_id bigint,p_state text,p_vehicle_id bigint,p_origin text,
                                p_limit integer,p_offset bigint,p_sort text)
RETURNS TABLE (items jsonb,total bigint)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_state IS NOT NULL AND p_state NOT IN ('open','closed') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"state"}';
    END IF;
    IF p_vehicle_id IS NOT NULL AND p_vehicle_id<=0 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"vehicle_id"}';
    END IF;
    IF p_origin IS NOT NULL AND p_origin NOT IN ('manual','auto_low_fuel') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"origin"}';
    END IF;
    IF p_limit IS NULL OR p_limit<1 OR p_limit>100 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"limit"}';
    END IF;
    IF p_offset IS NULL OR p_offset<0 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"offset"}';
    END IF;
    IF p_sort IS NULL OR p_sort NOT IN ('id','-id','opened_at','-opened_at') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"sort"}';
    END IF;
    RETURN QUERY
    WITH eligible AS MATERIALIZED (
        SELECT d.* FROM v_maintenance_details d
        WHERE (p_state IS NULL OR d.state=p_state) AND (p_vehicle_id IS NULL OR d.vehicle_id=p_vehicle_id)
          AND (p_origin IS NULL OR d.origin=p_origin)
    ), ordered AS (
        SELECT e.*,row_number() OVER (ORDER BY
            CASE WHEN p_sort='id' THEN e.id END ASC,
            CASE WHEN p_sort='-id' THEN e.id END DESC,
            CASE WHEN p_sort='opened_at' THEN e.opened_at END ASC,
            CASE WHEN p_sort='-opened_at' THEN e.opened_at END DESC,
            CASE WHEN p_sort IN ('id','opened_at') THEN e.id END ASC,
            e.id DESC) AS position FROM eligible e
    ), page AS (
        SELECT * FROM ordered ORDER BY position LIMIT p_limit OFFSET p_offset
    )
    SELECT coalesce(jsonb_agg(to_jsonb(p)-'position' ORDER BY p.position),'[]'::jsonb),
           (SELECT count(*) FROM eligible) FROM page p;
END;
$$;

CREATE FUNCTION get_maintenance_card(p_actor_id bigint,p_maintenance_id bigint)
RETURNS TABLE (card jsonb)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    RETURN QUERY SELECT to_jsonb(d) FROM v_maintenance_details d WHERE d.id=p_maintenance_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"maintenance_id"}';
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION list_maintenance(bigint,text,bigint,text,integer,bigint,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION get_maintenance_card(bigint,bigint) FROM PUBLIC;
