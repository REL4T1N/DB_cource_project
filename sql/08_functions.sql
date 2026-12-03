-- Pure calculation over the snapshots saved at rental start; no table access.
CREATE OR REPLACE FUNCTION calculate_price(
    elapsed_seconds numeric, distance_km integer, billing_mode text,
    unit_rate numeric, discount_pct numeric, services_total numeric
) RETURNS numeric
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE
SET search_path = pg_catalog
AS $$
DECLARE
    units numeric;
BEGIN
    IF elapsed_seconds IS NULL OR elapsed_seconds < 0
       OR elapsed_seconds IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric) THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'elapsed_seconds must be finite and nonnegative';
    END IF;
    IF distance_km IS NULL OR distance_km < 0 THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'distance_km must be nonnegative';
    END IF;
    IF billing_mode IS NULL OR billing_mode NOT IN ('minute', 'km') THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'billing_mode must be minute or km';
    END IF;
    IF unit_rate IS NULL OR unit_rate <= 0
       OR unit_rate IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric) THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'unit_rate must be finite and positive';
    END IF;
    IF discount_pct IS NULL OR discount_pct NOT BETWEEN 0 AND 100 THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'discount_pct must be between 0 and 100';
    END IF;
    IF services_total IS NULL OR services_total < 0
       OR services_total IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric) THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'services_total must be finite and nonnegative';
    END IF;
    units := CASE billing_mode WHEN 'minute' THEN greatest(1, ceil(elapsed_seconds / 60))
                               ELSE distance_km END;
    RETURN round(units * unit_rate * (1 - discount_pct / 100) + services_total, 2);
END;
$$;

-- Invoker rights: API supplies actor_id from its authenticated token.
-- P0001 MESSAGE is a stable API code; DETAIL contains JSON with the input field.
CREATE OR REPLACE FUNCTION start_rental(
    actor_id bigint, vehicle_id bigint, tariff_id bigint, service_ids bigint[],
    promo_code text, request_key uuid
) RETURNS TABLE (
    rental_id bigint, status text, start_time timestamptz, start_km integer,
    start_fuel smallint, selected_vehicle_id bigint, selected_tariff_id bigint,
    billing_mode text, unit_rate numeric, discount_pct numeric, service_snapshots jsonb
)
LANGUAGE plpgsql AS $$
#variable_conflict use_variable
DECLARE
    client_row users%ROWTYPE;
    car vehicles%ROWTYPE;
    trip rentals%ROWTYPE;
    license_row driving_licenses%ROWTYPE;
    model_row models%ROWTYPE;
    tariff_row tariffs%ROWTYPE;
    promo promocodes%ROWTYPE;
    assignment user_promocodes%ROWTYPE;
    normalized_services bigint[];
    normalized_code text := nullif(upper(btrim(promo_code)), '');
    payload jsonb;
    started timestamptz;
    moscow_today date;
    discount numeric := 0;
BEGIN
    -- All operations touching this client must use the same first lock.
    SELECT u.* INTO client_row FROM users u WHERE u.id=actor_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"actor_id"}';
    END IF;
    IF client_row.role <> 'client' THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN', DETAIL='{"field":"actor_id"}';
    END IF;
    IF request_key IS NULL THEN
        RAISE EXCEPTION USING MESSAGE='REQUEST_KEY_REQUIRED', DETAIL='{"field":"request_key"}';
    END IF;
    IF coalesce(array_ndims(service_ids),1) > 1 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_SERVICES', DETAIL='{"field":"service_ids"}';
    END IF;
    IF array_position(service_ids, NULL) IS NOT NULL THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_SERVICES', DETAIL='{"field":"service_ids"}';
    END IF;
    SELECT coalesce(array_agg(s.id ORDER BY s.id), '{}'::bigint[])
        INTO normalized_services FROM unnest(service_ids) AS s(id);
    IF cardinality(normalized_services) <> (SELECT count(DISTINCT s.id) FROM unnest(service_ids) s(id)) THEN
        RAISE EXCEPTION USING MESSAGE='DUPLICATE_SERVICES', DETAIL='{"field":"service_ids"}';
    END IF;
    payload := jsonb_build_object('vehicle_id',vehicle_id,'tariff_id',tariff_id,
                                 'service_ids',normalized_services,'promo_code',normalized_code);
    SELECT r.* INTO trip FROM rentals r WHERE r.user_id=actor_id AND r.start_key=request_key;
    IF FOUND THEN
        IF trip.start_payload IS DISTINCT FROM payload THEN
            RAISE EXCEPTION USING MESSAGE='KEY_REUSED', DETAIL='{"field":"request_key"}';
        END IF;
    ELSE
        IF tariff_id IS NULL THEN
            RAISE EXCEPTION USING MESSAGE='TARIFF_REQUIRED', DETAIL='{"field":"tariff_id"}';
        END IF;
        IF client_row.verification_status <> 'verified' THEN
            RAISE EXCEPTION USING MESSAGE='DRIVER_NOT_ELIGIBLE', DETAIL='{"field":"verification_status"}';
        END IF;
        IF EXISTS(SELECT FROM rentals r WHERE r.user_id=actor_id AND r.status='active') THEN
            RAISE EXCEPTION USING MESSAGE='ACTIVE_RENTAL', DETAIL='{"field":"actor_id"}';
        END IF;
        IF EXISTS(SELECT FROM rentals r WHERE r.user_id=actor_id AND r.status='completed'
                  AND r.price > coalesce((SELECT sum(p.amount) FROM payments p
                      WHERE p.rental_id=r.id AND p.status='succeeded'),0)) THEN
            RAISE EXCEPTION USING MESSAGE='OUTSTANDING_DEBT', DETAIL='{"field":"actor_id"}';
        END IF;
        SELECT v.* INTO car FROM vehicles v WHERE v.id=vehicle_id FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"vehicle_id"}';
        END IF;
        IF car.status <> 'available' OR car.fuel_level < 15
           OR EXISTS(SELECT FROM maintenance m WHERE m.vehicle_id=vehicle_id AND m.closed_at IS NULL)
           OR EXISTS(SELECT FROM rentals r WHERE r.vehicle_id=vehicle_id AND r.status='active') THEN
            RAISE EXCEPTION USING MESSAGE='VEHICLE_UNAVAILABLE', DETAIL='{"field":"vehicle_id"}';
        END IF;
        -- Lookup identifies a row only; its mutable state is read again under lock below.
        IF normalized_code IS NOT NULL THEN
            SELECT p.id INTO promo.id FROM promocodes p WHERE p.code=normalized_code;
            SELECT up.* INTO assignment FROM user_promocodes up
                WHERE up.user_id=actor_id AND up.promocode_id=promo.id FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING MESSAGE='INVALID_PROMOCODE', DETAIL='{"field":"promo_code"}';
            END IF;
        END IF;
        SELECT d.* INTO license_row FROM driving_licenses d WHERE d.user_id=actor_id FOR SHARE;
        PERFORM c.category FROM license_categories c WHERE c.license_id=license_row.id ORDER BY c.category FOR SHARE;
        SELECT m.* INTO model_row FROM models m WHERE m.id=car.model_id FOR SHARE;
        SELECT t.* INTO tariff_row FROM tariffs t WHERE t.id=tariff_id FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING MESSAGE='TARIFF_NOT_FOUND', DETAIL='{"field":"tariff_id"}';
        END IF;
        IF NOT tariff_row.enabled THEN
            RAISE EXCEPTION USING MESSAGE='TARIFF_UNAVAILABLE', DETAIL='{"field":"tariff_id"}';
        END IF;
        PERFORM s.id FROM services s WHERE s.id=ANY(normalized_services) ORDER BY s.id FOR SHARE;
        IF (SELECT count(*) FROM services s WHERE s.id=ANY(normalized_services) AND s.enabled)
           <> cardinality(normalized_services) THEN
            RAISE EXCEPTION USING MESSAGE='INVALID_SERVICES', DETAIL='{"field":"service_ids"}';
        END IF;
        IF normalized_code IS NOT NULL THEN
            SELECT p.* INTO promo FROM promocodes p WHERE p.id=assignment.promocode_id FOR SHARE;
        END IF;
        -- Database wall clock, after all potentially blocking locks; never session CURRENT_DATE.
        started := clock_timestamp();
        moscow_today := (started AT TIME ZONE 'Europe/Moscow')::date;
        IF client_row.birth_date > (moscow_today - interval '18 years')::date
           OR license_row.id IS NULL
           OR NOT (moscow_today BETWEEN license_row.issue_date AND license_row.expiration_date)
           OR NOT EXISTS(SELECT FROM license_categories c WHERE c.license_id=license_row.id
                         AND c.category=model_row.category) THEN
            RAISE EXCEPTION USING MESSAGE='DRIVER_NOT_ELIGIBLE', DETAIL='{"field":"driving_license"}';
        END IF;
        IF normalized_code IS NOT NULL THEN
            IF promo.id IS NULL OR promo.code <> normalized_code OR NOT promo.enabled OR assignment.used_at IS NOT NULL
               OR assignment.assigned_at > started
               OR NOT (started >= promo.valid_from AND started < promo.valid_until) THEN
                RAISE EXCEPTION USING MESSAGE='INVALID_PROMOCODE', DETAIL='{"field":"promo_code"}';
            END IF;
            discount := promo.percent;
        END IF;
        PERFORM set_config('app.actor_id',actor_id::text,true);
        INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,status,start_km,start_fuel,
                            billing_mode,unit_rate,discount_pct,start_key,start_payload)
        VALUES(actor_id,vehicle_id,tariff_id,started,'active',car.kilometrage,car.fuel_level,
               tariff_row.billing_mode,tariff_row.unit_rate,discount,request_key,payload)
        RETURNING * INTO trip;
        INSERT INTO rental_services(rental_id,service_id,unit_price)
            SELECT trip.id,s.id,s.price FROM services s WHERE s.id=ANY(normalized_services) ORDER BY s.id;
        IF normalized_code IS NOT NULL THEN
            UPDATE user_promocodes up SET rental_id=trip.id,used_at=started
                WHERE up.user_id=actor_id AND up.promocode_id=promo.id;
        END IF;
        UPDATE vehicles v SET status='rented' WHERE v.id=vehicle_id;
    END IF;
    -- Return only original start snapshots, including literal active after completion.
    RETURN QUERY SELECT trip.id,'active'::text,trip.start_time,trip.start_km,trip.start_fuel::smallint,
        trip.vehicle_id,trip.tariff_id,trip.billing_mode::text,trip.unit_rate::numeric,trip.discount_pct,
        coalesce((SELECT jsonb_agg(jsonb_build_object('service_id',rs.service_id,'unit_price',rs.unit_price)
                                  ORDER BY rs.service_id) FROM rental_services rs WHERE rs.rental_id=trip.id),'[]'::jsonb);
END;
$$;
