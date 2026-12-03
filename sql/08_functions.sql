-- Pure calculation over the snapshots saved at rental start; no table access.
CREATE FUNCTION calculate_price(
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
