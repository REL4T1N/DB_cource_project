CREATE FUNCTION prevent_odometer_decrease()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
BEGIN
    IF NEW.kilometrage < OLD.kilometrage THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'vehicle odometer cannot decrease';
    END IF;
    RETURN NEW;
END;
$function$;

CREATE FUNCTION protect_completed_rental()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
BEGIN
    -- Вставка истории и переход active → completed разрешены.
    -- После завершения запрещён даже UPDATE без изменения значений.
    IF OLD.status = 'completed' THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'completed rental is immutable';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$function$;

CREATE FUNCTION record_entity_audit()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog'
AS $function$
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

    -- Явный список полей исключает произвольные параметры запросов и будущие секреты.
    -- Обращение к users и driving_licenses не требуется.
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
    -- Журнал выбирается в схеме исходной таблицы независимо от search_path вызывающего.
    -- Используются права вызывающего; владельцам операций потребуется право INSERT.
    EXECUTE format('INSERT INTO %I.audit_log(entity, entity_id, action, actor_id, old_row, new_row)
                    VALUES ($1, $2, $3, $4, $5, $6)', TG_TABLE_SCHEMA)
    USING TG_TABLE_NAME, (coalesce(next_row, previous_row)->>'id')::bigint, TG_OP,
          actor, previous_row, next_row;
    RETURN NULL;
END;
$function$;

CREATE FUNCTION record_verification_audit()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
AS $function$
BEGIN
    IF nullif(current_setting('app.user_event',true),'') IN
        ('submit_license','decide_verification','block_client','unblock_client') THEN
        INSERT INTO audit_log(entity,entity_id,action,actor_id,old_row,new_row)
        VALUES ('users',NEW.id,'UPDATE',nullif(current_setting('app.actor_id',true),'')::bigint,
                verification_audit_state(OLD),verification_audit_state(NEW));
    END IF;
    RETURN NEW;
END $function$;

CREATE FUNCTION verification_audit_state(p_user users)
 RETURNS jsonb
 LANGUAGE sql
 STABLE
 SET search_path TO 'pg_catalog'
AS $function$
    SELECT jsonb_build_object('id',(p_user).id,
        'verification_status',(p_user).verification_status,'review_version',(p_user).review_version,
        'review_submitted_at',(p_user).review_submitted_at,'decision_by',(p_user).decision_by,
        'decision_at',(p_user).decision_at,'decision_reason_present',(p_user).decision_reason IS NOT NULL);
$function$;
CREATE TRIGGER vehicles_odometer_monotonic
BEFORE UPDATE ON vehicles
FOR EACH ROW EXECUTE FUNCTION prevent_odometer_decrease();
CREATE TRIGGER rentals_completed_immutable
BEFORE UPDATE OR DELETE ON rentals
FOR EACH ROW EXECUTE FUNCTION protect_completed_rental();
CREATE TRIGGER rentals_audit
AFTER INSERT OR UPDATE OR DELETE ON rentals
FOR EACH ROW EXECUTE FUNCTION record_entity_audit();
CREATE TRIGGER vehicles_audit
AFTER INSERT OR UPDATE OR DELETE ON vehicles
FOR EACH ROW EXECUTE FUNCTION record_entity_audit();
CREATE TRIGGER verification_user_audit AFTER UPDATE ON users
FOR EACH ROW EXECUTE FUNCTION record_verification_audit();
DO $$ BEGIN
    EXECUTE format('ALTER FUNCTION record_verification_audit() SET search_path=pg_catalog,%I,pg_temp', current_schema());
END $$;
REVOKE ALL ON FUNCTION record_entity_audit(), record_verification_audit(), verification_audit_state(users) FROM PUBLIC;
