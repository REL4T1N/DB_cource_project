-- Fleet operations use the same vehicle row lock as rental and maintenance.
CREATE FUNCTION create_vehicle(p_actor_id bigint,p_model_id bigint,p_plate text,p_vin text,
    p_year integer,p_fuel_type text,p_fuel integer,p_km integer,p_commissioned_at timestamptz)
RETURNS TABLE (card jsonb)
LANGUAGE plpgsql AS $$
DECLARE saved vehicles%ROWTYPE; constraint_name text;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_model_id IS NULL OR p_model_id<=0 OR nullif(btrim(p_plate),'') IS NULL
       OR p_vin IS NULL OR upper(btrim(p_vin)) !~ '^[A-HJ-NPR-Z0-9]{17}$'
       OR p_year IS NULL OR p_year NOT BETWEEN 1886 AND 32767
       OR nullif(btrim(p_fuel_type),'') IS NULL OR p_fuel IS NULL OR p_fuel NOT BETWEEN 0 AND 100
       OR p_km IS NULL OR p_km<0 OR p_commissioned_at IS NULL OR NOT isfinite(p_commissioned_at)
       OR p_year>extract(year FROM p_commissioned_at AT TIME ZONE 'Europe/Moscow') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE';
    END IF;
    PERFORM set_config('app.actor_id',p_actor_id::text,true);
    INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,
                         fuel_level,kilometrage,status,commissioned_at)
        VALUES(p_model_id,upper(btrim(p_plate)),upper(btrim(p_vin)),p_year,btrim(p_fuel_type),
               p_fuel,p_km,CASE WHEN p_fuel<15 THEN 'maintenance' ELSE 'available' END,p_commissioned_at)
        RETURNING * INTO saved;
    IF p_fuel<15 THEN
        INSERT INTO maintenance(vehicle_id,origin,reason,opened_at)
            VALUES(saved.id,'auto_low_fuel','low_fuel',p_commissioned_at);
    END IF;
    RETURN QUERY SELECT to_jsonb(saved);
EXCEPTION
    WHEN unique_violation THEN
        GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
        IF constraint_name IN ('vehicles_license_plate_number_key','vehicles_vin_key') THEN
            RAISE EXCEPTION USING MESSAGE='RESOURCE_EXISTS', DETAIL=jsonb_build_object('field',
                CASE WHEN constraint_name='vehicles_vin_key' THEN 'vin' ELSE 'license_plate_number' END)::text;
        END IF;
        RAISE;
    WHEN foreign_key_violation THEN
        GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
        IF constraint_name='vehicles_model_id_fkey' THEN
            RAISE EXCEPTION USING MESSAGE='INVALID_REFERENCE', DETAIL='{"field":"model_id"}';
        END IF;
        RAISE;
END;
$$;

CREATE FUNCTION patch_vehicle(p_actor_id bigint,p_id bigint,p_model_id bigint,p_plate text,p_vin text,
                              p_year integer,p_fuel_type text)
RETURNS TABLE (card jsonb)
LANGUAGE plpgsql AS $$
DECLARE before_car vehicles%ROWTYPE; saved vehicles%ROWTYPE; constraint_name text;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_id IS NULL OR p_id<=0 OR num_nonnulls(p_model_id,p_plate,p_vin,p_year,p_fuel_type)=0
       OR (p_model_id IS NOT NULL AND p_model_id<=0)
       OR (p_plate IS NOT NULL AND btrim(p_plate)='')
       OR (p_vin IS NOT NULL AND upper(btrim(p_vin)) !~ '^[A-HJ-NPR-Z0-9]{17}$')
       OR (p_year IS NOT NULL AND p_year NOT BETWEEN 1886 AND 32767)
       OR (p_fuel_type IS NOT NULL AND btrim(p_fuel_type)='') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE';
    END IF;
    SELECT * INTO before_car FROM vehicles WHERE id=p_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"vehicle_id"}'; END IF;
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_year>extract(year FROM before_car.commissioned_at AT TIME ZONE 'Europe/Moscow') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE', DETAIL='{"field":"manufacture_year"}';
    END IF;
    -- This query runs after the wait in a fresh READ COMMITTED snapshot.
    IF p_model_id IS NOT NULL AND p_model_id<>before_car.model_id
       AND EXISTS(SELECT FROM rentals WHERE vehicle_id=p_id) THEN
        RAISE EXCEPTION USING MESSAGE='HISTORY_CONFLICT', DETAIL='{"field":"model_id"}';
    END IF;
    PERFORM set_config('app.actor_id',p_actor_id::text,true);
    UPDATE vehicles SET model_id=coalesce(p_model_id,before_car.model_id),
        license_plate_number=coalesce(upper(btrim(p_plate)),before_car.license_plate_number),
        vin=coalesce(upper(btrim(p_vin)),before_car.vin), manufacture_year=coalesce(p_year,before_car.manufacture_year),
        fuel_type=coalesce(btrim(p_fuel_type),before_car.fuel_type)
        WHERE id=p_id RETURNING * INTO saved;
    RETURN QUERY SELECT to_jsonb(saved);
EXCEPTION
    WHEN unique_violation THEN
        GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
        IF constraint_name IN ('vehicles_license_plate_number_key','vehicles_vin_key') THEN
            RAISE EXCEPTION USING MESSAGE='RESOURCE_EXISTS', DETAIL=jsonb_build_object('field',
                CASE WHEN constraint_name='vehicles_vin_key' THEN 'vin' ELSE 'license_plate_number' END)::text;
        END IF;
        RAISE;
    WHEN foreign_key_violation THEN
        GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
        IF constraint_name='vehicles_model_id_fkey' THEN
            RAISE EXCEPTION USING MESSAGE='INVALID_REFERENCE', DETAIL='{"field":"model_id"}';
        END IF;
        RAISE;
END;
$$;

CREATE FUNCTION delete_vehicle(p_actor_id bigint,p_id bigint)
RETURNS TABLE (deleted_id bigint)
LANGUAGE plpgsql AS $$
DECLARE constraint_name text;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    SELECT id INTO deleted_id FROM vehicles WHERE id=p_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"vehicle_id"}'; END IF;
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    PERFORM set_config('app.actor_id',p_actor_id::text,true);
    DELETE FROM vehicles WHERE id=p_id;
    RETURN NEXT;
EXCEPTION WHEN foreign_key_violation THEN
    GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
    IF constraint_name IN ('rentals_vehicle_id_fkey','maintenance_vehicle_id_fkey') THEN
        RAISE EXCEPTION USING MESSAGE='RESOURCE_IN_USE';
    END IF;
    RAISE;
END;
$$;

CREATE FUNCTION get_vehicle_card(p_actor_id bigint,p_id bigint)
RETURNS TABLE (card jsonb)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    RETURN QUERY SELECT to_jsonb(v) FROM vehicles v WHERE v.id=p_id;
    IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"vehicle_id"}'; END IF;
END;
$$;

CREATE FUNCTION list_vehicles(p_actor_id bigint,p_brand_id bigint,p_model_id bigint,p_status text,p_fuel_type text,
                              p_limit integer,p_offset bigint,p_sort text)
RETURNS TABLE (items jsonb,total bigint)
LANGUAGE plpgsql STABLE AS $$
DECLARE sort_column text; sort_direction text;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF (p_brand_id IS NOT NULL AND p_brand_id<=0) OR (p_model_id IS NOT NULL AND p_model_id<=0)
       OR (p_status IS NOT NULL AND p_status NOT IN ('available','rented','maintenance')) THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY';
    END IF;
    IF p_limit IS NULL OR p_limit<1 OR p_limit>100 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"limit"}';
    END IF;
    IF p_offset IS NULL OR p_offset<0 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"offset"}';
    END IF;
    IF p_sort IS NULL OR p_sort NOT IN ('id','-id','license_plate_number','-license_plate_number',
                                      'kilometrage','-kilometrage','fuel_level','-fuel_level') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"sort"}';
    END IF;
    sort_column := ltrim(p_sort,'-');
    sort_direction := CASE WHEN left(p_sort,1)='-' THEN 'DESC' ELSE 'ASC' END;
    RETURN QUERY EXECUTE format($query$
        WITH eligible AS MATERIALIZED (
            SELECT v.* FROM vehicles v JOIN models m ON m.id=v.model_id
            WHERE ($1 IS NULL OR m.brand_id=$1) AND ($2 IS NULL OR v.model_id=$2)
              AND ($3 IS NULL OR v.status=$3) AND ($4 IS NULL OR v.fuel_type=$4)
        ), ordered AS (
            SELECT e.*,row_number() OVER (ORDER BY %I %s,id ASC) AS position FROM eligible e
        ), page AS (SELECT * FROM ordered ORDER BY position LIMIT $5 OFFSET $6)
        SELECT coalesce(jsonb_agg(to_jsonb(p)-'position' ORDER BY p.position),'[]'::jsonb),
            (SELECT count(*) FROM eligible) FROM page p
        $query$,sort_column,sort_direction)
        USING p_brand_id,p_model_id,p_status,p_fuel_type,p_limit,p_offset;
END;
$$;

REVOKE ALL ON FUNCTION create_vehicle(bigint,bigint,text,text,integer,text,integer,integer,timestamptz),
    patch_vehicle(bigint,bigint,bigint,text,text,integer,text), delete_vehicle(bigint,bigint),
    get_vehicle_card(bigint,bigint), list_vehicles(bigint,bigint,bigint,text,text,integer,bigint,text) FROM PUBLIC;
