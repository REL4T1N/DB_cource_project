CREATE OR REPLACE FUNCTION sql_reference_55.prevent_odometer_decrease()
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

CREATE OR REPLACE FUNCTION sql_reference_55.protect_completed_rental()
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

CREATE OR REPLACE FUNCTION sql_reference_55.record_entity_audit()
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

CREATE OR REPLACE FUNCTION sql_reference_55.record_verification_audit()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'sql_reference_55', 'pg_temp'
AS $function$
BEGIN
    IF nullif(current_setting('app.user_event',true),'') IN
        ('submit_license','decide_verification','block_client','unblock_client') THEN
        INSERT INTO audit_log(entity,entity_id,action,actor_id,old_row,new_row)
        VALUES ('users',NEW.id,'UPDATE',nullif(current_setting('app.actor_id',true),'')::bigint,
                verification_audit_state(OLD),verification_audit_state(NEW));
    END IF;
    RETURN NEW;
END $function$

CREATE OR REPLACE FUNCTION sql_reference_55.report_analytics(actor bigint, report_id integer, p_from timestamp with time zone, p_to timestamp with time zone, minimum bigint)
 RETURNS TABLE(items jsonb)
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'sql_reference_55', 'pg_temp'
AS $function$
BEGIN
 IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 IF report_id IS NULL OR report_id NOT IN (1,2,3,5,6,7,8) THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
 IF report_id IN (1,3) THEN
  IF p_from IS NOT NULL OR p_to IS NOT NULL THEN RAISE EXCEPTION USING MESSAGE='INVALID_QUERY'; END IF;
 ELSE
  IF p_from IS NULL OR p_to IS NULL OR NOT isfinite(p_from) OR NOT isfinite(p_to) OR p_from>=p_to THEN RAISE EXCEPTION USING MESSAGE='INVALID_QUERY'; END IF;
 END IF;
 IF (report_id=2 AND (minimum IS NULL OR minimum<0)) OR (report_id<>2 AND minimum IS NOT NULL) THEN RAISE EXCEPTION USING MESSAGE='INVALID_QUERY'; END IF;
 CASE report_id
 WHEN 1 THEN RETURN QUERY SELECT coalesce(jsonb_agg(to_jsonb(result) ORDER BY result.id),'[]'::jsonb) FROM (
SELECT * FROM v_available_vehicles ORDER BY id
) result;
 WHEN 2 THEN RETURN QUERY SELECT coalesce(jsonb_agg(to_jsonb(result) ORDER BY result.trips DESC,result.id),'[]'::jsonb) FROM (
SELECT b.id,b.name,count(*) AS trips
FROM rentals r JOIN vehicles v ON v.id=r.vehicle_id JOIN models m ON m.id=v.model_id
JOIN brands b ON b.id=m.brand_id
WHERE r.start_time>=p_from AND r.start_time<p_to
GROUP BY b.id HAVING count(*)>=minimum ORDER BY trips DESC,b.id
) result;
 WHEN 3 THEN RETURN QUERY SELECT coalesce(jsonb_agg(to_jsonb(result) ORDER BY result.id),'[]'::jsonb) FROM (
SELECT u.id,u.full_name FROM users u WHERE role='client'
AND NOT EXISTS (SELECT FROM rentals r WHERE r.user_id=u.id) ORDER BY u.id
) result;
 WHEN 5 THEN RETURN QUERY SELECT coalesce(jsonb_agg(to_jsonb(result) ORDER BY result.orders DESC,result.id),'[]'::jsonb) FROM (
-- У услуги без заказов r.id равен NULL. COUNT(r.id) вернёт 0; COUNT(*) посчитал бы строку.
SELECT s.id,s.name,count(r.id) AS orders FROM services s
LEFT JOIN rental_services rs ON rs.service_id=s.id
LEFT JOIN rentals r ON r.id=rs.rental_id AND r.start_time>=p_from AND r.start_time<p_to
GROUP BY s.id ORDER BY orders DESC,s.id
) result;
 WHEN 6 THEN RETURN QUERY SELECT coalesce(jsonb_agg(to_jsonb(result) ORDER BY result.brand_id,result.position),'[]'::jsonb) FROM (
WITH counts AS (
    SELECT m.brand_id,v.id,count(r.id) AS trips FROM vehicles v JOIN models m ON m.id=v.model_id
    LEFT JOIN rentals r ON r.vehicle_id=v.id AND r.start_time>=p_from AND r.start_time<p_to
    GROUP BY m.brand_id,v.id
), ranked AS (
    -- Нумерация начинается заново для каждой марки. При равном числе поездок первым идёт меньший ID.
    SELECT *,row_number() OVER (PARTITION BY brand_id ORDER BY trips DESC,id) AS position FROM counts
)
SELECT * FROM ranked WHERE position<=3 ORDER BY brand_id,position
) result;
 WHEN 7 THEN RETURN QUERY SELECT coalesce(jsonb_agg(to_jsonb(result) ORDER BY result.month),'[]'::jsonb) FROM (
WITH months AS (
    -- Календарь сохраняет месяцы без оплат, чтобы LAG сравнивал соседние календарные месяцы.
    SELECT g::date AS month FROM generate_series(
        date_trunc('month',p_from::timestamptz AT TIME ZONE 'Europe/Moscow'),
        date_trunc('month',(p_to::timestamptz-interval '1 microsecond') AT TIME ZONE 'Europe/Moscow'),
        interval '1 month') g
), totals AS (
    SELECT date_trunc('month',attempted_at AT TIME ZONE 'Europe/Moscow')::date AS month,sum(amount) AS revenue
    FROM payments WHERE status='succeeded' AND attempted_at>=p_from AND attempted_at<p_to GROUP BY 1
), series AS (
    SELECT m.month,coalesce(t.revenue,0) AS revenue FROM months m LEFT JOIN totals t USING(month)
), differences AS (
    SELECT *,lag(revenue) OVER (ORDER BY month) AS previous FROM series
)
-- При нулевой выручке в прошлом месяце процент изменения не определён: NULLIF предотвращает деление на ноль.
SELECT month,revenue,revenue-previous AS change,round(100*(revenue-previous)/nullif(previous,0),2) AS change_pct
FROM differences ORDER BY month
) result;
 WHEN 8 THEN RETURN QUERY SELECT coalesce(jsonb_agg(to_jsonb(result) ORDER BY result.position,result.id),'[]'::jsonb) FROM (
WITH windows AS (
    SELECT id,greatest(commissioned_at,p_from::timestamptz) AS lo,
           least(current_timestamp,p_to::timestamptz) AS hi FROM vehicles
), hours AS (
    SELECT w.id,extract(epoch FROM w.hi-w.lo) AS observed_seconds,
           -- Считаем только пересечение аренды с окном наблюдения. Для открытой аренды берём конец окна.
           coalesce(sum(extract(epoch FROM least(coalesce(r.end_time,w.hi),w.hi)-greatest(r.start_time,w.lo)))
               FILTER (WHERE r.id IS NOT NULL),0) AS occupied_seconds
    FROM windows w LEFT JOIN rentals r ON r.vehicle_id=w.id AND r.start_time<w.hi AND (r.end_time IS NULL OR r.end_time>w.lo)
    WHERE w.lo<w.hi GROUP BY w.id,w.lo,w.hi
), ratios AS (
    SELECT *,100*occupied_seconds/observed_seconds AS pct FROM hours
)
SELECT id,round(observed_seconds/3600,2) AS observed_hours,round(occupied_seconds/3600,2) AS occupied_hours,
       round(pct,2) AS utilization_pct,dense_rank() OVER (ORDER BY pct DESC) AS position
FROM ratios ORDER BY position,id
) result;
 END CASE;
END $function$

CREATE OR REPLACE FUNCTION sql_reference_55.report_current_debts(p_actor_id bigint)
 RETURNS TABLE(items jsonb)
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'sql_reference_55', 'pg_temp'
AS $function$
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
$function$;

CREATE OR REPLACE FUNCTION sql_reference_55.report_monthly_revenue(p_actor_id bigint, p_from timestamp with time zone, p_to timestamp with time zone)
 RETURNS TABLE(items jsonb)
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'sql_reference_55', 'pg_temp'
AS $function$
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
$function$;

CREATE OR REPLACE FUNCTION sql_reference_55.verification_audit_state(p_user users)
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
