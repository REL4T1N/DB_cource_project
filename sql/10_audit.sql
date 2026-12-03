CREATE TABLE audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity text NOT NULL CHECK (entity IN ('rentals', 'vehicles')),
    entity_id bigint NOT NULL,
    action text NOT NULL CHECK (action IN ('INSERT', 'UPDATE', 'DELETE')),
    -- No FK: the journal must survive removal of an otherwise unused actor.
    actor_id bigint CHECK (actor_id > 0),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    old_row jsonb,
    new_row jsonb,
    CHECK ((action = 'INSERT' AND old_row IS NULL AND new_row IS NOT NULL)
        OR (action = 'UPDATE' AND old_row IS NOT NULL AND new_row IS NOT NULL)
        OR (action = 'DELETE' AND old_row IS NOT NULL AND new_row IS NULL))
);

CREATE FUNCTION record_entity_audit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    actor_text text := nullif(current_setting('app.actor_id', true), '');
    actor bigint;
    previous_row jsonb;
    next_row jsonb;
    allowed_fields text[];
BEGIN
    IF actor_text IS NOT NULL THEN
        BEGIN
            actor := actor_text::bigint;
        EXCEPTION WHEN invalid_text_representation OR numeric_value_out_of_range THEN
            RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'app.actor_id must be a positive bigint';
        END;
        IF actor <= 0 THEN
            RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'app.actor_id must be a positive bigint';
        END IF;
    END IF;

    -- Explicit allowlists: arbitrary request payloads and future secret columns
    -- are never copied. No access to users or driving_licenses is needed.
    IF TG_TABLE_NAME = 'rentals' THEN
        allowed_fields := ARRAY['id','user_id','vehicle_id','tariff_id','start_time','end_time',
            'status','start_km','end_km','distance_km','start_fuel','end_fuel',
            'billing_mode','unit_rate','discount_pct','price','start_key','finish_key'];
    ELSE
        allowed_fields := ARRAY['id','model_id','license_plate_number','vin','manufacture_year',
            'fuel_type','fuel_level','kilometrage','status','commissioned_at'];
    END IF;
    IF TG_OP <> 'INSERT' THEN
        SELECT jsonb_object_agg(key, value) INTO previous_row
        FROM jsonb_each(to_jsonb(OLD)) WHERE key = ANY(allowed_fields);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        SELECT jsonb_object_agg(key, value) INTO next_row
        FROM jsonb_each(to_jsonb(NEW)) WHERE key = ANY(allowed_fields);
    END IF;
    -- Bind the destination to the source table's schema, independent of the
    -- caller's search_path. Invoker rights; future operation owners need INSERT.
    EXECUTE format('INSERT INTO %I.audit_log(entity, entity_id, action, actor_id, old_row, new_row)
                    VALUES ($1, $2, $3, $4, $5, $6)', TG_TABLE_SCHEMA)
    USING TG_TABLE_NAME, (coalesce(next_row, previous_row)->>'id')::bigint, TG_OP,
          actor, previous_row, next_row;
    RETURN NULL;
END;
$$;

CREATE TRIGGER rentals_audit
AFTER INSERT OR UPDATE OR DELETE ON rentals
FOR EACH ROW EXECUTE FUNCTION record_entity_audit();

CREATE TRIGGER vehicles_audit
AFTER INSERT OR UPDATE OR DELETE ON vehicles
FOR EACH ROW EXECUTE FUNCTION record_entity_audit();
