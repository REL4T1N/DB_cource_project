--
-- PostgreSQL database dump
--


-- Dumped from database version 16.15 (Debian 16.15-1.pgdg13+2)
-- Dumped by pg_dump version 17.12 (Debian 17.12-0+deb13u1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: sql_reference_55; Type: SCHEMA; Schema: -; Owner: carsharing_owner
--

CREATE SCHEMA sql_reference_55;


ALTER SCHEMA sql_reference_55 OWNER TO carsharing_owner;

--
-- Name: fuel_percent; Type: DOMAIN; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE DOMAIN sql_reference_55.fuel_percent AS smallint
	CONSTRAINT fuel_percent_check CHECK (((VALUE >= 0) AND (VALUE <= 100)));


ALTER DOMAIN sql_reference_55.fuel_percent OWNER TO carsharing_owner;

--
-- Name: money_rub; Type: DOMAIN; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE DOMAIN sql_reference_55.money_rub AS numeric(14,2)
	CONSTRAINT money_rub_check CHECK (((VALUE >= (0)::numeric) AND (VALUE <> 'NaN'::numeric)));


ALTER DOMAIN sql_reference_55.money_rub OWNER TO carsharing_owner;

--
-- Name: tariff_mode; Type: DOMAIN; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE DOMAIN sql_reference_55.tariff_mode AS text
	CONSTRAINT tariff_mode_check CHECK ((VALUE = ANY (ARRAY['minute'::text, 'km'::text])));


ALTER DOMAIN sql_reference_55.tariff_mode OWNER TO carsharing_owner;

--
-- Name: prevent_odometer_decrease(); Type: FUNCTION; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE FUNCTION sql_reference_55.prevent_odometer_decrease() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
    IF NEW.kilometrage < OLD.kilometrage THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'vehicle odometer cannot decrease';
    END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION sql_reference_55.prevent_odometer_decrease() OWNER TO carsharing_owner;

--
-- Name: protect_completed_rental(); Type: FUNCTION; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE FUNCTION sql_reference_55.protect_completed_rental() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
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
$$;


ALTER FUNCTION sql_reference_55.protect_completed_rental() OWNER TO carsharing_owner;

--
-- Name: record_entity_audit(); Type: FUNCTION; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE FUNCTION sql_reference_55.record_entity_audit() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $_$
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
$_$;


ALTER FUNCTION sql_reference_55.record_entity_audit() OWNER TO carsharing_owner;

--
-- Name: record_verification_audit(); Type: FUNCTION; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE FUNCTION sql_reference_55.record_verification_audit() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'sql_reference_55', 'pg_temp'
    AS $$
BEGIN
    IF nullif(current_setting('app.user_event',true),'') IN
        ('submit_license','decide_verification','block_client','unblock_client') THEN
        INSERT INTO audit_log(entity,entity_id,action,actor_id,old_row,new_row)
        VALUES ('users',NEW.id,'UPDATE',nullif(current_setting('app.actor_id',true),'')::bigint,
                verification_audit_state(OLD),verification_audit_state(NEW));
    END IF;
    RETURN NEW;
END $$;


ALTER FUNCTION sql_reference_55.record_verification_audit() OWNER TO carsharing_owner;

--
-- Name: report_analytics(bigint, integer, timestamp with time zone, timestamp with time zone, bigint); Type: FUNCTION; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE FUNCTION sql_reference_55.report_analytics(actor bigint, report_id integer, p_from timestamp with time zone, p_to timestamp with time zone, minimum bigint) RETURNS TABLE(items jsonb)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'sql_reference_55', 'pg_temp'
    AS $$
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
END $$;


ALTER FUNCTION sql_reference_55.report_analytics(actor bigint, report_id integer, p_from timestamp with time zone, p_to timestamp with time zone, minimum bigint) OWNER TO carsharing_owner;

--
-- Name: report_current_debts(bigint); Type: FUNCTION; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE FUNCTION sql_reference_55.report_current_debts(p_actor_id bigint) RETURNS TABLE(items jsonb)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'sql_reference_55', 'pg_temp'
    AS $$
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


ALTER FUNCTION sql_reference_55.report_current_debts(p_actor_id bigint) OWNER TO carsharing_owner;

--
-- Name: report_monthly_revenue(bigint, timestamp with time zone, timestamp with time zone); Type: FUNCTION; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE FUNCTION sql_reference_55.report_monthly_revenue(p_actor_id bigint, p_from timestamp with time zone, p_to timestamp with time zone) RETURNS TABLE(items jsonb)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'sql_reference_55', 'pg_temp'
    AS $$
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


ALTER FUNCTION sql_reference_55.report_monthly_revenue(p_actor_id bigint, p_from timestamp with time zone, p_to timestamp with time zone) OWNER TO carsharing_owner;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: users; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.users (
    id bigint NOT NULL,
    full_name text NOT NULL,
    phone text NOT NULL,
    email text NOT NULL,
    birth_date date NOT NULL,
    password_hash text NOT NULL,
    role text DEFAULT 'client'::text NOT NULL,
    verification_status text DEFAULT 'pending'::text,
    review_version integer DEFAULT 0 NOT NULL,
    review_submitted_at timestamp with time zone,
    decision_by bigint,
    decision_at timestamp with time zone,
    decision_reason text,
    rating numeric(2,1),
    CONSTRAINT orm_cutover_55 CHECK ((id IS NOT NULL)),
    CONSTRAINT users_check CHECK ((((role = 'admin'::text) AND (verification_status IS NULL)) OR ((role = 'client'::text) AND (verification_status IS NOT NULL) AND (verification_status = ANY (ARRAY['pending'::text, 'verified'::text, 'rejected'::text, 'blocked'::text]))))),
    CONSTRAINT users_email_check CHECK (((email = lower(btrim(email))) AND (POSITION(('@'::text) IN (email)) > 1))),
    CONSTRAINT users_full_name_check CHECK ((btrim(full_name) <> ''::text)),
    CONSTRAINT users_phone_check CHECK ((phone ~ '^\+[1-9][0-9]{7,14}$'::text)),
    CONSTRAINT users_rating_check CHECK (((rating >= (0)::numeric) AND (rating <= (5)::numeric))),
    CONSTRAINT users_review_version_check CHECK ((review_version >= 0)),
    CONSTRAINT users_role_check CHECK ((role = ANY (ARRAY['client'::text, 'admin'::text])))
);


ALTER TABLE sql_reference_55.users OWNER TO carsharing_owner;

--
-- Name: verification_audit_state(sql_reference_55.users); Type: FUNCTION; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE FUNCTION sql_reference_55.verification_audit_state(p_user sql_reference_55.users) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog'
    AS $$
    SELECT jsonb_build_object('id',(p_user).id,
        'verification_status',(p_user).verification_status,'review_version',(p_user).review_version,
        'review_submitted_at',(p_user).review_submitted_at,'decision_by',(p_user).decision_by,
        'decision_at',(p_user).decision_at,'decision_reason_present',(p_user).decision_reason IS NOT NULL);
$$;


ALTER FUNCTION sql_reference_55.verification_audit_state(p_user sql_reference_55.users) OWNER TO carsharing_owner;

--
-- Name: audit_log; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.audit_log (
    id bigint NOT NULL,
    entity text NOT NULL,
    entity_id bigint NOT NULL,
    action text NOT NULL,
    actor_id bigint,
    changed_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    old_row jsonb,
    new_row jsonb,
    CONSTRAINT audit_log_action_check CHECK ((action = ANY (ARRAY['INSERT'::text, 'UPDATE'::text, 'DELETE'::text]))),
    CONSTRAINT audit_log_actor_id_check CHECK ((actor_id > 0)),
    CONSTRAINT audit_log_check CHECK ((((action = 'INSERT'::text) AND (old_row IS NULL) AND (new_row IS NOT NULL)) OR ((action = 'UPDATE'::text) AND (old_row IS NOT NULL) AND (new_row IS NOT NULL)) OR ((action = 'DELETE'::text) AND (old_row IS NOT NULL) AND (new_row IS NULL)))),
    CONSTRAINT audit_log_entity_check CHECK ((entity = ANY (ARRAY['rentals'::text, 'vehicles'::text, 'users'::text])))
);


ALTER TABLE sql_reference_55.audit_log OWNER TO carsharing_owner;

--
-- Name: audit_log_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.audit_log ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.audit_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: brands; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.brands (
    id bigint NOT NULL,
    name text NOT NULL,
    CONSTRAINT brands_name_check CHECK ((length(btrim(name)) > 0))
);


ALTER TABLE sql_reference_55.brands OWNER TO carsharing_owner;

--
-- Name: brands_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.brands ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.brands_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: driving_licenses; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.driving_licenses (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    driving_license_id text NOT NULL,
    issue_date date NOT NULL,
    expiration_date date NOT NULL,
    CONSTRAINT driving_licenses_check CHECK ((expiration_date > issue_date))
);


ALTER TABLE sql_reference_55.driving_licenses OWNER TO carsharing_owner;

--
-- Name: driving_licenses_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.driving_licenses ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.driving_licenses_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: license_categories; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.license_categories (
    license_id bigint NOT NULL,
    category text NOT NULL,
    CONSTRAINT license_categories_category_check CHECK ((category ~ '^[A-Z][A-Z0-9]*$'::text))
);


ALTER TABLE sql_reference_55.license_categories OWNER TO carsharing_owner;

--
-- Name: lock_driving_licenses; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.lock_driving_licenses AS
 SELECT id,
    user_id,
    issue_date,
    expiration_date,
    true AS lock_only
   FROM sql_reference_55.driving_licenses;


ALTER VIEW sql_reference_55.lock_driving_licenses OWNER TO carsharing_owner;

--
-- Name: lock_license_categories; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.lock_license_categories AS
 SELECT license_id,
    category,
    true AS lock_only
   FROM sql_reference_55.license_categories;


ALTER VIEW sql_reference_55.lock_license_categories OWNER TO carsharing_owner;

--
-- Name: models; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.models (
    id bigint NOT NULL,
    brand_id bigint NOT NULL,
    name text NOT NULL,
    category text NOT NULL,
    CONSTRAINT models_category_check CHECK ((category ~ '^[A-Z][A-Z0-9]*$'::text)),
    CONSTRAINT models_name_check CHECK ((length(btrim(name)) > 0))
);


ALTER TABLE sql_reference_55.models OWNER TO carsharing_owner;

--
-- Name: lock_models; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.lock_models AS
 SELECT id,
    category,
    true AS lock_only
   FROM sql_reference_55.models;


ALTER VIEW sql_reference_55.lock_models OWNER TO carsharing_owner;

--
-- Name: promocodes; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.promocodes (
    id bigint NOT NULL,
    code text NOT NULL,
    percent numeric(5,2) NOT NULL,
    valid_from timestamp with time zone NOT NULL,
    valid_until timestamp with time zone NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    CONSTRAINT promocodes_check CHECK ((valid_until > valid_from)),
    CONSTRAINT promocodes_code_check CHECK (((code = upper(btrim(code))) AND (code <> ''::text))),
    CONSTRAINT promocodes_percent_check CHECK (((percent > (0)::numeric) AND (percent <= (100)::numeric)))
);


ALTER TABLE sql_reference_55.promocodes OWNER TO carsharing_owner;

--
-- Name: lock_promocodes; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.lock_promocodes AS
 SELECT id,
    code,
    enabled,
    percent,
    valid_from,
    valid_until,
    true AS lock_only
   FROM sql_reference_55.promocodes;


ALTER VIEW sql_reference_55.lock_promocodes OWNER TO carsharing_owner;

--
-- Name: services; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.services (
    id bigint NOT NULL,
    name text NOT NULL,
    price sql_reference_55.money_rub NOT NULL,
    enabled boolean DEFAULT true NOT NULL
);


ALTER TABLE sql_reference_55.services OWNER TO carsharing_owner;

--
-- Name: lock_services; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.lock_services AS
 SELECT id,
    enabled,
    price,
    true AS lock_only
   FROM sql_reference_55.services;


ALTER VIEW sql_reference_55.lock_services OWNER TO carsharing_owner;

--
-- Name: tariffs; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.tariffs (
    id bigint NOT NULL,
    name text NOT NULL,
    billing_mode sql_reference_55.tariff_mode NOT NULL,
    unit_rate sql_reference_55.money_rub NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    CONSTRAINT tariffs_unit_rate_check CHECK (((unit_rate)::numeric > (0)::numeric))
);


ALTER TABLE sql_reference_55.tariffs OWNER TO carsharing_owner;

--
-- Name: lock_tariffs; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.lock_tariffs AS
 SELECT id,
    enabled,
    billing_mode,
    unit_rate,
    true AS lock_only
   FROM sql_reference_55.tariffs;


ALTER VIEW sql_reference_55.lock_tariffs OWNER TO carsharing_owner;

--
-- Name: lock_users; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.lock_users AS
 SELECT id,
    role,
    birth_date,
    verification_status,
    true AS lock_only
   FROM sql_reference_55.users;


ALTER VIEW sql_reference_55.lock_users OWNER TO carsharing_owner;

--
-- Name: maintenance; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.maintenance (
    id bigint NOT NULL,
    vehicle_id bigint NOT NULL,
    opened_by bigint,
    closed_by bigint,
    source_rental_id bigint,
    origin text NOT NULL,
    reason text NOT NULL,
    opened_at timestamp with time zone NOT NULL,
    closed_at timestamp with time zone,
    open_key uuid,
    close_key uuid,
    close_km integer,
    close_fuel sql_reference_55.fuel_percent,
    CONSTRAINT maintenance_check CHECK ((((origin = 'manual'::text) AND (opened_by IS NOT NULL) AND (open_key IS NOT NULL) AND (source_rental_id IS NULL)) OR ((origin = 'auto_low_fuel'::text) AND (opened_by IS NULL) AND (open_key IS NULL) AND (reason = 'low_fuel'::text)))),
    CONSTRAINT maintenance_check1 CHECK (((num_nonnulls(closed_by, closed_at, close_key, close_km, close_fuel) = ANY (ARRAY[0, 5])) AND (closed_at >= opened_at))),
    CONSTRAINT maintenance_close_fuel_check CHECK (((close_fuel)::smallint >= 15)),
    CONSTRAINT maintenance_close_km_check CHECK ((close_km >= 0)),
    CONSTRAINT maintenance_reason_check CHECK ((btrim(reason) <> ''::text))
);


ALTER TABLE sql_reference_55.maintenance OWNER TO carsharing_owner;

--
-- Name: maintenance_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.maintenance ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.maintenance_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: models_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.models ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.models_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: payments; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.payments (
    id bigint NOT NULL,
    rental_id bigint NOT NULL,
    amount sql_reference_55.money_rub NOT NULL,
    status text NOT NULL,
    attempted_at timestamp with time zone NOT NULL,
    request_key uuid NOT NULL,
    CONSTRAINT payments_status_check CHECK ((status = ANY (ARRAY['succeeded'::text, 'failed'::text])))
);


ALTER TABLE sql_reference_55.payments OWNER TO carsharing_owner;

--
-- Name: mv_monthly_revenue; Type: MATERIALIZED VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE MATERIALIZED VIEW sql_reference_55.mv_monthly_revenue AS
 SELECT (date_trunc('month'::text, (attempted_at AT TIME ZONE 'Europe/Moscow'::text)))::date AS month,
    sum((amount)::numeric) AS revenue
   FROM sql_reference_55.payments
  WHERE (status = 'succeeded'::text)
  GROUP BY ((date_trunc('month'::text, (attempted_at AT TIME ZONE 'Europe/Moscow'::text)))::date)
  WITH NO DATA;


ALTER MATERIALIZED VIEW sql_reference_55.mv_monthly_revenue OWNER TO carsharing_owner;

--
-- Name: payment_simulator_config; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.payment_simulator_config (
    singleton boolean DEFAULT true NOT NULL,
    decline boolean DEFAULT false NOT NULL,
    CONSTRAINT payment_simulator_config_singleton_check CHECK (singleton)
);


ALTER TABLE sql_reference_55.payment_simulator_config OWNER TO carsharing_owner;

--
-- Name: payments_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.payments ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.payments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: promocodes_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.promocodes ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.promocodes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: rental_services; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.rental_services (
    rental_id bigint NOT NULL,
    service_id bigint NOT NULL,
    unit_price sql_reference_55.money_rub NOT NULL
);


ALTER TABLE sql_reference_55.rental_services OWNER TO carsharing_owner;

--
-- Name: rentals; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.rentals (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    vehicle_id bigint NOT NULL,
    tariff_id bigint NOT NULL,
    start_time timestamp with time zone NOT NULL,
    end_time timestamp with time zone,
    status text NOT NULL,
    start_km integer NOT NULL,
    end_km integer,
    distance_km integer,
    start_fuel sql_reference_55.fuel_percent NOT NULL,
    end_fuel sql_reference_55.fuel_percent,
    billing_mode sql_reference_55.tariff_mode NOT NULL,
    unit_rate sql_reference_55.money_rub NOT NULL,
    discount_pct numeric(5,2) DEFAULT 0 NOT NULL,
    price sql_reference_55.money_rub,
    start_key uuid NOT NULL,
    finish_key uuid,
    start_payload jsonb NOT NULL,
    finish_payload jsonb,
    CONSTRAINT rentals_check CHECK ((((status = 'active'::text) AND (num_nonnulls(end_time, end_km, distance_km, end_fuel, price, finish_key, finish_payload) = 0)) OR ((status = 'completed'::text) AND (num_nulls(end_time, end_km, distance_km, end_fuel, price, finish_key, finish_payload) = 0) AND (end_time >= start_time) AND (end_km >= start_km) AND (distance_km = (end_km - start_km))))),
    CONSTRAINT rentals_discount_pct_check CHECK (((discount_pct >= (0)::numeric) AND (discount_pct <= (100)::numeric))),
    CONSTRAINT rentals_start_fuel_check CHECK (((start_fuel)::smallint >= 15)),
    CONSTRAINT rentals_start_km_check CHECK ((start_km >= 0)),
    CONSTRAINT rentals_status_check CHECK ((status = ANY (ARRAY['active'::text, 'completed'::text]))),
    CONSTRAINT rentals_unit_rate_check CHECK (((unit_rate)::numeric > (0)::numeric))
);


ALTER TABLE sql_reference_55.rentals OWNER TO carsharing_owner;

--
-- Name: rentals_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.rentals ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.rentals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: schema_migrations; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.schema_migrations (
    version text NOT NULL,
    applied_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);


ALTER TABLE sql_reference_55.schema_migrations OWNER TO carsharing_owner;

--
-- Name: services_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.services ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.services_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: tariffs_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.tariffs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.tariffs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: user_promocodes; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.user_promocodes (
    user_id bigint NOT NULL,
    promocode_id bigint NOT NULL,
    assigned_at timestamp with time zone NOT NULL,
    rental_id bigint,
    used_at timestamp with time zone,
    CONSTRAINT user_promocodes_check CHECK ((((used_at IS NULL) = (rental_id IS NULL)) AND (used_at >= assigned_at)))
);


ALTER TABLE sql_reference_55.user_promocodes OWNER TO carsharing_owner;

--
-- Name: users_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.users ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.users_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: vehicles; Type: TABLE; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TABLE sql_reference_55.vehicles (
    id bigint NOT NULL,
    model_id bigint NOT NULL,
    license_plate_number text NOT NULL,
    vin text NOT NULL,
    manufacture_year smallint NOT NULL,
    fuel_type text NOT NULL,
    fuel_level sql_reference_55.fuel_percent NOT NULL,
    kilometrage integer NOT NULL,
    status text NOT NULL,
    commissioned_at timestamp with time zone NOT NULL,
    CONSTRAINT vehicles_check CHECK (((status <> 'available'::text) OR ((fuel_level)::smallint >= 15))),
    CONSTRAINT vehicles_kilometrage_check CHECK ((kilometrage >= 0)),
    CONSTRAINT vehicles_license_plate_number_check CHECK (((license_plate_number = upper(btrim(license_plate_number))) AND (license_plate_number <> ''::text))),
    CONSTRAINT vehicles_status_check CHECK ((status = ANY (ARRAY['available'::text, 'rented'::text, 'maintenance'::text]))),
    CONSTRAINT vehicles_vin_check CHECK ((vin ~ '^[A-HJ-NPR-Z0-9]{17}$'::text))
);


ALTER TABLE sql_reference_55.vehicles OWNER TO carsharing_owner;

--
-- Name: v_available_vehicles; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.v_available_vehicles AS
 SELECT v.id,
    b.name AS brand,
    m.name AS model,
    v.license_plate_number,
    v.fuel_level,
    t.tariffs
   FROM (((sql_reference_55.vehicles v
     JOIN sql_reference_55.models m ON ((m.id = v.model_id)))
     JOIN sql_reference_55.brands b ON ((b.id = m.brand_id)))
     CROSS JOIN ( SELECT jsonb_agg(jsonb_build_object('id', tariffs.id, 'name', tariffs.name, 'billing_mode', tariffs.billing_mode, 'unit_rate', tariffs.unit_rate, 'currency', 'RUB') ORDER BY tariffs.id) AS tariffs
           FROM sql_reference_55.tariffs
          WHERE tariffs.enabled) t)
  WHERE ((v.status = 'available'::text) AND ((v.fuel_level)::smallint >= 15) AND (t.tariffs IS NOT NULL) AND (NOT (EXISTS ( SELECT
           FROM sql_reference_55.maintenance x
          WHERE ((x.vehicle_id = v.id) AND (x.closed_at IS NULL))))) AND (NOT (EXISTS ( SELECT
           FROM sql_reference_55.rentals r
          WHERE ((r.vehicle_id = v.id) AND (r.status = 'active'::text))))));


ALTER VIEW sql_reference_55.v_available_vehicles OWNER TO carsharing_owner;

--
-- Name: v_available_vehicle_catalog; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.v_available_vehicle_catalog AS
 SELECT a.id,
    a.brand,
    a.model,
    a.license_plate_number,
    a.fuel_level,
    a.tariffs,
    v.model_id,
    m.brand_id,
    v.fuel_type,
    v.kilometrage
   FROM ((sql_reference_55.v_available_vehicles a
     JOIN sql_reference_55.vehicles v ON ((v.id = a.id)))
     JOIN sql_reference_55.models m ON ((m.id = v.model_id)));


ALTER VIEW sql_reference_55.v_available_vehicle_catalog OWNER TO carsharing_owner;

--
-- Name: v_maintenance_details; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.v_maintenance_details AS
 SELECT m.id,
    m.vehicle_id,
    m.source_rental_id,
    m.origin,
    m.reason,
    m.opened_by,
    m.closed_by,
    m.opened_at,
    m.closed_at,
    m.close_km,
    m.close_fuel,
        CASE
            WHEN (m.closed_at IS NULL) THEN 'open'::text
            ELSE 'closed'::text
        END AS state,
    v.license_plate_number,
    v.status AS vehicle_status,
    v.kilometrage,
    v.fuel_level
   FROM (sql_reference_55.maintenance m
     JOIN sql_reference_55.vehicles v ON ((v.id = m.vehicle_id)));


ALTER VIEW sql_reference_55.v_maintenance_details OWNER TO carsharing_owner;

--
-- Name: v_rental_details; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.v_rental_details AS
 SELECT r.id,
    r.user_id,
    r.vehicle_id,
    r.tariff_id,
    r.start_time,
    r.end_time,
    r.status,
    r.start_km,
    r.end_km,
    r.distance_km,
    r.start_fuel,
    r.end_fuel,
    r.billing_mode,
    r.unit_rate,
    r.discount_pct,
    r.price,
    r.start_key,
    r.finish_key,
    r.start_payload,
    r.finish_payload,
    u.full_name,
    v.license_plate_number,
    COALESCE(s.items, '[]'::jsonb) AS services,
    COALESCE(p.paid, (0)::numeric) AS paid,
    COALESCE(p.attempts, (0)::bigint) AS payment_attempts
   FROM ((((sql_reference_55.rentals r
     JOIN sql_reference_55.users u ON ((u.id = r.user_id)))
     JOIN sql_reference_55.vehicles v ON ((v.id = r.vehicle_id)))
     LEFT JOIN LATERAL ( SELECT jsonb_agg(jsonb_build_object('id', s_1.id, 'name', s_1.name, 'price', rs.unit_price) ORDER BY s_1.id) AS items
           FROM (sql_reference_55.rental_services rs
             JOIN sql_reference_55.services s_1 ON ((s_1.id = rs.service_id)))
          WHERE (rs.rental_id = r.id)) s ON (true))
     LEFT JOIN LATERAL ( SELECT sum((payments.amount)::numeric) FILTER (WHERE (payments.status = 'succeeded'::text)) AS paid,
            count(*) AS attempts
           FROM sql_reference_55.payments
          WHERE (payments.rental_id = r.id)) p ON (true));


ALTER VIEW sql_reference_55.v_rental_details OWNER TO carsharing_owner;

--
-- Name: v_rental_cards; Type: VIEW; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE VIEW sql_reference_55.v_rental_cards AS
 SELECT d.id,
    d.user_id,
    d.vehicle_id,
    d.tariff_id,
    d.start_time,
    d.end_time,
    d.status,
    d.start_km,
    d.end_km,
    d.distance_km,
    d.start_fuel,
    d.end_fuel,
    d.billing_mode,
    d.unit_rate,
    d.discount_pct,
    d.price,
    d.start_key,
    d.finish_key,
    d.start_payload,
    d.finish_payload,
    d.full_name,
    d.license_plate_number,
    d.services,
    d.paid,
    d.payment_attempts,
    GREATEST((COALESCE((d.price)::numeric, (0)::numeric) - d.paid), (0)::numeric) AS debt,
    COALESCE(p.items, '[]'::jsonb) AS payment_history
   FROM (sql_reference_55.v_rental_details d
     LEFT JOIN LATERAL ( SELECT jsonb_agg(jsonb_build_object('id', p_1.id, 'amount', p_1.amount, 'status', p_1.status, 'attempted_at', p_1.attempted_at) ORDER BY p_1.attempted_at, p_1.id) AS items
           FROM sql_reference_55.payments p_1
          WHERE (p_1.rental_id = d.id)) p ON (true));


ALTER VIEW sql_reference_55.v_rental_cards OWNER TO carsharing_owner;

--
-- Name: vehicles_id_seq; Type: SEQUENCE; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE sql_reference_55.vehicles ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME sql_reference_55.vehicles_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Data for Name: audit_log; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (1, 'vehicles', 1, 'INSERT', NULL, '2026-12-10 11:50:26.658369+00', NULL, '{"id": 1, "vin": "ABCDEFGH123456789", "status": "available", "model_id": 1, "fuel_type": "petrol", "fuel_level": 50, "kilometrage": 60, "commissioned_at": "2024-01-01T00:00:00+00:00", "manufacture_year": 2020, "license_plate_number": "CTRL"}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (2, 'rentals', 1, 'INSERT', NULL, '2026-12-10 11:50:26.660018+00', NULL, '{"id": 1, "price": 300.00, "end_km": 20, "status": "completed", "user_id": 1, "end_fuel": 50, "end_time": "2025-01-05T07:30:00+00:00", "start_km": 0, "start_key": "0b1cdc9f-e1f9-29e4-69c5-a54ffe0b2ed5", "tariff_id": 1, "unit_rate": 10.00, "finish_key": "cae8a623-cc41-7d21-9936-676028e26d4f", "start_fuel": 50, "start_time": "2025-01-05T07:00:00+00:00", "vehicle_id": 1, "distance_km": 20, "billing_mode": "minute", "discount_pct": 0.00}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (3, 'rentals', 2, 'INSERT', NULL, '2026-12-10 11:50:26.660223+00', NULL, '{"id": 2, "price": 200.00, "end_km": 40, "status": "completed", "user_id": 1, "end_fuel": 50, "end_time": "2025-01-20T07:20:00+00:00", "start_km": 20, "start_key": "cff850f1-6499-e786-b92c-b825a79bf173", "tariff_id": 1, "unit_rate": 10.00, "finish_key": "3ad32b99-9fe4-b4b2-f622-9acc5630e97b", "start_fuel": 50, "start_time": "2025-01-20T07:00:00+00:00", "vehicle_id": 1, "distance_km": 20, "billing_mode": "minute", "discount_pct": 0.00}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (4, 'rentals', 3, 'INSERT', NULL, '2026-12-10 11:50:26.660359+00', NULL, '{"id": 3, "price": 600.00, "end_km": 60, "status": "completed", "user_id": 1, "end_fuel": 50, "end_time": "2025-02-02T08:00:00+00:00", "start_km": 40, "start_key": "6ca83fb3-f716-a14a-1ff7-b596c9ac8f19", "tariff_id": 1, "unit_rate": 10.00, "finish_key": "25b93ae8-3ec0-0678-4ad1-3edc0ab8b11e", "start_fuel": 50, "start_time": "2025-02-02T07:00:00+00:00", "vehicle_id": 1, "distance_km": 20, "billing_mode": "minute", "discount_pct": 0.00}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (5, 'vehicles', 2, 'INSERT', NULL, '2026-12-10 11:50:26.661534+00', NULL, '{"id": 2, "vin": "ABCDEFGH123456780", "status": "rented", "model_id": 1, "fuel_type": "petrol", "fuel_level": 50, "kilometrage": 100, "commissioned_at": "2025-01-01T00:00:00+00:00", "manufacture_year": 2020, "license_plate_number": "ACTIVE"}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (6, 'vehicles', 3, 'INSERT', NULL, '2026-12-10 11:50:26.66164+00', NULL, '{"id": 3, "vin": "ABCDEFGH123456781", "status": "maintenance", "model_id": 1, "fuel_type": "petrol", "fuel_level": 14, "kilometrage": 100, "commissioned_at": "2025-01-01T00:00:00+00:00", "manufacture_year": 2020, "license_plate_number": "MAINT"}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (7, 'rentals', 4, 'INSERT', NULL, '2026-12-10 11:50:26.661925+00', NULL, '{"id": 4, "price": null, "end_km": null, "status": "active", "user_id": 2, "end_fuel": null, "end_time": null, "start_km": 100, "start_key": "10000000-0000-0000-0000-000000000001", "tariff_id": 1, "unit_rate": 10.00, "finish_key": null, "start_fuel": 50, "start_time": "2025-03-01T00:00:00+00:00", "vehicle_id": 2, "distance_km": null, "billing_mode": "minute", "discount_pct": 0.00}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (8, 'rentals', 5, 'INSERT', 4, '2026-12-10 11:50:26.785438+00', NULL, '{"id": 5, "price": null, "end_km": null, "status": "active", "user_id": 4, "end_fuel": null, "end_time": null, "start_km": 60, "start_key": "20000000-0000-0000-0000-000000000001", "tariff_id": 1, "unit_rate": 10.00, "finish_key": null, "start_fuel": 50, "start_time": "2026-12-10T14:50:26.781584+03:00", "vehicle_id": 1, "distance_km": null, "billing_mode": "minute", "discount_pct": 0.00}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (9, 'vehicles', 1, 'UPDATE', 4, '2026-12-10 11:50:26.787544+00', '{"id": 1, "vin": "ABCDEFGH123456789", "status": "available", "model_id": 1, "fuel_type": "petrol", "fuel_level": 50, "kilometrage": 60, "commissioned_at": "2024-01-01T03:00:00+03:00", "manufacture_year": 2020, "license_plate_number": "CTRL"}', '{"id": 1, "vin": "ABCDEFGH123456789", "status": "rented", "model_id": 1, "fuel_type": "petrol", "fuel_level": 50, "kilometrage": 60, "commissioned_at": "2024-01-01T03:00:00+03:00", "manufacture_year": 2020, "license_plate_number": "CTRL"}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (10, 'rentals', 5, 'UPDATE', 4, '2026-12-10 11:50:26.812965+00', '{"id": 5, "price": null, "end_km": null, "status": "active", "user_id": 4, "end_fuel": null, "end_time": null, "start_km": 60, "start_key": "20000000-0000-0000-0000-000000000001", "tariff_id": 1, "unit_rate": 10.00, "finish_key": null, "start_fuel": 50, "start_time": "2026-12-10T14:50:26.781584+03:00", "vehicle_id": 1, "distance_km": null, "billing_mode": "minute", "discount_pct": 0.00}', '{"id": 5, "price": 10.00, "end_km": 70, "status": "completed", "user_id": 4, "end_fuel": 14, "end_time": "2026-12-10T14:50:26.808687+03:00", "start_km": 60, "start_key": "20000000-0000-0000-0000-000000000001", "tariff_id": 1, "unit_rate": 10.00, "finish_key": "20000000-0000-0000-0000-000000000002", "start_fuel": 50, "start_time": "2026-12-10T14:50:26.781584+03:00", "vehicle_id": 1, "distance_km": 10, "billing_mode": "minute", "discount_pct": 0.00}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (11, 'vehicles', 1, 'UPDATE', 4, '2026-12-10 11:50:26.816798+00', '{"id": 1, "vin": "ABCDEFGH123456789", "status": "rented", "model_id": 1, "fuel_type": "petrol", "fuel_level": 50, "kilometrage": 60, "commissioned_at": "2024-01-01T03:00:00+03:00", "manufacture_year": 2020, "license_plate_number": "CTRL"}', '{"id": 1, "vin": "ABCDEFGH123456789", "status": "maintenance", "model_id": 1, "fuel_type": "petrol", "fuel_level": 14, "kilometrage": 70, "commissioned_at": "2024-01-01T03:00:00+03:00", "manufacture_year": 2020, "license_plate_number": "CTRL"}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (12, 'vehicles', 3, 'UPDATE', 3, '2026-12-10 11:50:26.869957+00', '{"id": 3, "vin": "ABCDEFGH123456781", "status": "maintenance", "model_id": 1, "fuel_type": "petrol", "fuel_level": 14, "kilometrage": 100, "commissioned_at": "2025-01-01T03:00:00+03:00", "manufacture_year": 2020, "license_plate_number": "MAINT"}', '{"id": 3, "vin": "ABCDEFGH123456781", "status": "available", "model_id": 1, "fuel_type": "petrol", "fuel_level": 50, "kilometrage": 100, "commissioned_at": "2025-01-01T03:00:00+03:00", "manufacture_year": 2020, "license_plate_number": "MAINT"}');
INSERT INTO sql_reference_55.audit_log OVERRIDING SYSTEM VALUE VALUES (13, 'vehicles', 3, 'UPDATE', 3, '2026-12-10 11:50:26.890115+00', '{"id": 3, "vin": "ABCDEFGH123456781", "status": "available", "model_id": 1, "fuel_type": "petrol", "fuel_level": 50, "kilometrage": 100, "commissioned_at": "2025-01-01T03:00:00+03:00", "manufacture_year": 2020, "license_plate_number": "MAINT"}', '{"id": 3, "vin": "ABCDEFGH123456781", "status": "maintenance", "model_id": 1, "fuel_type": "petrol", "fuel_level": 50, "kilometrage": 100, "commissioned_at": "2025-01-01T03:00:00+03:00", "manufacture_year": 2020, "license_plate_number": "MAINT"}');


--
-- Data for Name: brands; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.brands OVERRIDING SYSTEM VALUE VALUES (1, 'Контроль');


--
-- Data for Name: driving_licenses; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.driving_licenses OVERRIDING SYSTEM VALUE VALUES (1, 4, 'REFERENCE-LICENSE', '2020-01-01', '2099-01-01');


--
-- Data for Name: license_categories; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.license_categories VALUES (1, 'B');


--
-- Data for Name: maintenance; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.maintenance OVERRIDING SYSTEM VALUE VALUES (2, 1, NULL, NULL, 5, 'auto_low_fuel', 'low_fuel', '2026-12-10 11:50:26.808687+00', NULL, NULL, NULL, NULL, NULL);
INSERT INTO sql_reference_55.maintenance OVERRIDING SYSTEM VALUE VALUES (1, 3, 3, 3, NULL, 'manual', 'Reference maintenance', '2025-03-01 00:00:00+00', '2026-12-10 11:50:26.86688+00', '10000000-0000-0000-0000-000000000002', '20000000-0000-0000-0000-000000000004', 100, 50);
INSERT INTO sql_reference_55.maintenance OVERRIDING SYSTEM VALUE VALUES (3, 3, 3, NULL, NULL, 'manual', 'Reference next inspection', '2026-12-10 11:50:26.88762+00', NULL, '20000000-0000-0000-0000-000000000005', NULL, NULL, NULL);


--
-- Data for Name: models; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.models OVERRIDING SYSTEM VALUE VALUES (1, 1, 'Модель', 'B');


--
-- Data for Name: payment_simulator_config; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.payment_simulator_config VALUES (true, true);


--
-- Data for Name: payments; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.payments OVERRIDING SYSTEM VALUE VALUES (1, 1, 300.00, 'succeeded', '2025-01-05 07:30:00+00', 'cae8a623-cc41-7d21-9936-676028e26d4f');
INSERT INTO sql_reference_55.payments OVERRIDING SYSTEM VALUE VALUES (2, 2, 200.00, 'succeeded', '2025-01-20 07:20:00+00', '3ad32b99-9fe4-b4b2-f622-9acc5630e97b');
INSERT INTO sql_reference_55.payments OVERRIDING SYSTEM VALUE VALUES (4, 3, 600.00, 'failed', '2025-02-02 08:00:00+00', '25b93ae8-3ec0-0678-4ad1-3edc0ab8b11e');
INSERT INTO sql_reference_55.payments OVERRIDING SYSTEM VALUE VALUES (5, 5, 10.00, 'failed', '2026-12-10 11:50:26.808687+00', '20000000-0000-0000-0000-000000000002');
INSERT INTO sql_reference_55.payments OVERRIDING SYSTEM VALUE VALUES (6, 5, 10.00, 'failed', '2026-12-10 11:50:26.836632+00', '20000000-0000-0000-0000-000000000003');


--
-- Data for Name: promocodes; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.promocodes OVERRIDING SYSTEM VALUE VALUES (1, 'REFERENCE', 10.00, '2025-01-01 00:00:00+00', '2030-01-01 00:00:00+00', true);


--
-- Data for Name: rental_services; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--



--
-- Data for Name: rentals; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.rentals OVERRIDING SYSTEM VALUE VALUES (1, 1, 1, 1, '2025-01-05 07:00:00+00', '2025-01-05 07:30:00+00', 'completed', 0, 20, 20, 50, 50, 'minute', 10.00, 0.00, 300.00, '0b1cdc9f-e1f9-29e4-69c5-a54ffe0b2ed5', 'cae8a623-cc41-7d21-9936-676028e26d4f', '{}', '{}');
INSERT INTO sql_reference_55.rentals OVERRIDING SYSTEM VALUE VALUES (2, 1, 1, 1, '2025-01-20 07:00:00+00', '2025-01-20 07:20:00+00', 'completed', 20, 40, 20, 50, 50, 'minute', 10.00, 0.00, 200.00, 'cff850f1-6499-e786-b92c-b825a79bf173', '3ad32b99-9fe4-b4b2-f622-9acc5630e97b', '{}', '{}');
INSERT INTO sql_reference_55.rentals OVERRIDING SYSTEM VALUE VALUES (3, 1, 1, 1, '2025-02-02 07:00:00+00', '2025-02-02 08:00:00+00', 'completed', 40, 60, 20, 50, 50, 'minute', 10.00, 0.00, 600.00, '6ca83fb3-f716-a14a-1ff7-b596c9ac8f19', '25b93ae8-3ec0-0678-4ad1-3edc0ab8b11e', '{}', '{}');
INSERT INTO sql_reference_55.rentals OVERRIDING SYSTEM VALUE VALUES (4, 2, 2, 1, '2025-03-01 00:00:00+00', NULL, 'active', 100, NULL, NULL, 50, NULL, 'minute', 10.00, 0.00, NULL, '10000000-0000-0000-0000-000000000001', NULL, '{"tariff_id": 1, "promo_code": null, "vehicle_id": 2, "service_ids": []}', NULL);
INSERT INTO sql_reference_55.rentals OVERRIDING SYSTEM VALUE VALUES (5, 4, 1, 1, '2026-12-10 11:50:26.781584+00', '2026-12-10 11:50:26.808687+00', 'completed', 60, 70, 10, 50, 14, 'minute', 10.00, 0.00, 10.00, '20000000-0000-0000-0000-000000000001', '20000000-0000-0000-0000-000000000002', '{"tariff_id": 1, "promo_code": null, "vehicle_id": 1, "service_ids": []}', '{"end_km": 70, "end_fuel": 14}');


--
-- Data for Name: schema_migrations; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.schema_migrations VALUES ('01_schema.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('02_constraints.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('05_migration.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('07_views.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('08_functions.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('08_functions.sql:start_rental_v1', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('08_functions.sql:finish_payment_maintenance_v1', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('09_triggers.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('10_audit.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('11_indexes.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('15_accounts.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('17_administration.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('19_verifications.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('21_rental_catalog.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('23_revenue_report.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('25_maintenance_reading.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('27_current_debts.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('29_client_blocking.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('31_brand_model_crud.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('33_vehicle_crud.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('35_offer_crud.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('37_promocodes.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('39_analytics_reports.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('41_operation_views.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('43_orm_accounts.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('45_verification_audit.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('47_client_blocking_orm.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('49_fleet_orm.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('51_offers_orm.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('53_operation_reads_orm.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('55_retire_legacy_functions.sql', '2026-12-10 11:50:26.552398+00');
INSERT INTO sql_reference_55.schema_migrations VALUES ('56_backend_roles.sql', '2026-12-10 11:50:26.626232+00');


--
-- Data for Name: services; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--



--
-- Data for Name: tariffs; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.tariffs OVERRIDING SYSTEM VALUE VALUES (1, 'Минута', 'minute', 10.00, true);


--
-- Data for Name: user_promocodes; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.user_promocodes VALUES (2, 1, '2025-02-01 00:00:00+00', NULL, NULL);


--
-- Data for Name: users; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.users OVERRIDING SYSTEM VALUE VALUES (1, 'Первый', '+71111111111', 'one@test.local', '1990-01-01', 'disabled', 'client', 'pending', 0, NULL, NULL, NULL, NULL, NULL);
INSERT INTO sql_reference_55.users OVERRIDING SYSTEM VALUE VALUES (2, 'Второй', '+72222222222', 'two@test.local', '1992-01-01', 'disabled', 'client', 'verified', 0, NULL, NULL, NULL, NULL, NULL);
INSERT INTO sql_reference_55.users OVERRIDING SYSTEM VALUE VALUES (3, 'Reference administrator', '+73333333333', 'admin@example.test', '1980-01-01', 'disabled', 'admin', NULL, 0, NULL, NULL, NULL, NULL, NULL);
INSERT INTO sql_reference_55.users OVERRIDING SYSTEM VALUE VALUES (4, 'Receipt client', '+74444444444', 'receipts@example.test', '1990-01-01', 'disabled', 'client', 'verified', 0, NULL, NULL, NULL, NULL, NULL);


--
-- Data for Name: vehicles; Type: TABLE DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

INSERT INTO sql_reference_55.vehicles OVERRIDING SYSTEM VALUE VALUES (2, 1, 'ACTIVE', 'ABCDEFGH123456780', 2020, 'petrol', 50, 100, 'rented', '2025-01-01 00:00:00+00');
INSERT INTO sql_reference_55.vehicles OVERRIDING SYSTEM VALUE VALUES (1, 1, 'CTRL', 'ABCDEFGH123456789', 2020, 'petrol', 14, 70, 'maintenance', '2024-01-01 00:00:00+00');
INSERT INTO sql_reference_55.vehicles OVERRIDING SYSTEM VALUE VALUES (3, 1, 'MAINT', 'ABCDEFGH123456781', 2020, 'petrol', 50, 100, 'maintenance', '2025-01-01 00:00:00+00');


--
-- Name: audit_log_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.audit_log_id_seq', 13, true);


--
-- Name: brands_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.brands_id_seq', 1, true);


--
-- Name: driving_licenses_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.driving_licenses_id_seq', 1, true);


--
-- Name: maintenance_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.maintenance_id_seq', 3, true);


--
-- Name: models_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.models_id_seq', 1, true);


--
-- Name: payments_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.payments_id_seq', 6, true);


--
-- Name: promocodes_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.promocodes_id_seq', 1, true);


--
-- Name: rentals_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.rentals_id_seq', 5, true);


--
-- Name: services_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.services_id_seq', 1, false);


--
-- Name: tariffs_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.tariffs_id_seq', 1, true);


--
-- Name: users_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.users_id_seq', 4, true);


--
-- Name: vehicles_id_seq; Type: SEQUENCE SET; Schema: sql_reference_55; Owner: carsharing_owner
--

SELECT pg_catalog.setval('sql_reference_55.vehicles_id_seq', 3, true);


--
-- Name: audit_log audit_log_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.audit_log
    ADD CONSTRAINT audit_log_pkey PRIMARY KEY (id);


--
-- Name: brands brands_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.brands
    ADD CONSTRAINT brands_pkey PRIMARY KEY (id);


--
-- Name: driving_licenses driving_licenses_driving_license_id_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.driving_licenses
    ADD CONSTRAINT driving_licenses_driving_license_id_key UNIQUE (driving_license_id);


--
-- Name: driving_licenses driving_licenses_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.driving_licenses
    ADD CONSTRAINT driving_licenses_pkey PRIMARY KEY (id);


--
-- Name: driving_licenses driving_licenses_user_id_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.driving_licenses
    ADD CONSTRAINT driving_licenses_user_id_key UNIQUE (user_id);


--
-- Name: license_categories license_categories_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.license_categories
    ADD CONSTRAINT license_categories_pkey PRIMARY KEY (license_id, category);


--
-- Name: maintenance maintenance_closed_by_close_key_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.maintenance
    ADD CONSTRAINT maintenance_closed_by_close_key_key UNIQUE (closed_by, close_key);


--
-- Name: maintenance maintenance_opened_by_open_key_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.maintenance
    ADD CONSTRAINT maintenance_opened_by_open_key_key UNIQUE (opened_by, open_key);


--
-- Name: maintenance maintenance_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.maintenance
    ADD CONSTRAINT maintenance_pkey PRIMARY KEY (id);


--
-- Name: maintenance maintenance_source_rental_id_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.maintenance
    ADD CONSTRAINT maintenance_source_rental_id_key UNIQUE (source_rental_id);


--
-- Name: models models_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.models
    ADD CONSTRAINT models_pkey PRIMARY KEY (id);


--
-- Name: payment_simulator_config payment_simulator_config_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.payment_simulator_config
    ADD CONSTRAINT payment_simulator_config_pkey PRIMARY KEY (singleton);


--
-- Name: payments payments_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.payments
    ADD CONSTRAINT payments_pkey PRIMARY KEY (id);


--
-- Name: payments payments_rental_id_request_key_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.payments
    ADD CONSTRAINT payments_rental_id_request_key_key UNIQUE (rental_id, request_key);


--
-- Name: promocodes promocodes_code_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.promocodes
    ADD CONSTRAINT promocodes_code_key UNIQUE (code);


--
-- Name: promocodes promocodes_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.promocodes
    ADD CONSTRAINT promocodes_pkey PRIMARY KEY (id);


--
-- Name: rental_services rental_services_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rental_services
    ADD CONSTRAINT rental_services_pkey PRIMARY KEY (rental_id, service_id);


--
-- Name: rentals rentals_id_user_id_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rentals
    ADD CONSTRAINT rentals_id_user_id_key UNIQUE (id, user_id);


--
-- Name: rentals rentals_id_vehicle_id_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rentals
    ADD CONSTRAINT rentals_id_vehicle_id_key UNIQUE (id, vehicle_id);


--
-- Name: rentals rentals_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rentals
    ADD CONSTRAINT rentals_pkey PRIMARY KEY (id);


--
-- Name: rentals rentals_user_id_finish_key_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rentals
    ADD CONSTRAINT rentals_user_id_finish_key_key UNIQUE (user_id, finish_key);


--
-- Name: rentals rentals_user_id_start_key_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rentals
    ADD CONSTRAINT rentals_user_id_start_key_key UNIQUE (user_id, start_key);


--
-- Name: schema_migrations schema_migrations_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);


--
-- Name: services services_name_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.services
    ADD CONSTRAINT services_name_key UNIQUE (name);


--
-- Name: services services_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.services
    ADD CONSTRAINT services_pkey PRIMARY KEY (id);


--
-- Name: tariffs tariffs_name_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.tariffs
    ADD CONSTRAINT tariffs_name_key UNIQUE (name);


--
-- Name: tariffs tariffs_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.tariffs
    ADD CONSTRAINT tariffs_pkey PRIMARY KEY (id);


--
-- Name: user_promocodes user_promocodes_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.user_promocodes
    ADD CONSTRAINT user_promocodes_pkey PRIMARY KEY (user_id, promocode_id);


--
-- Name: user_promocodes user_promocodes_rental_id_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.user_promocodes
    ADD CONSTRAINT user_promocodes_rental_id_key UNIQUE (rental_id);


--
-- Name: users users_email_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.users
    ADD CONSTRAINT users_email_key UNIQUE (email);


--
-- Name: users users_phone_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.users
    ADD CONSTRAINT users_phone_key UNIQUE (phone);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: vehicles vehicles_license_plate_number_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.vehicles
    ADD CONSTRAINT vehicles_license_plate_number_key UNIQUE (license_plate_number);


--
-- Name: vehicles vehicles_pkey; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.vehicles
    ADD CONSTRAINT vehicles_pkey PRIMARY KEY (id);


--
-- Name: vehicles vehicles_vin_key; Type: CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.vehicles
    ADD CONSTRAINT vehicles_vin_key UNIQUE (vin);


--
-- Name: available_vehicles_id; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE INDEX available_vehicles_id ON sql_reference_55.vehicles USING btree (id) WHERE ((status = 'available'::text) AND ((fuel_level)::smallint >= 15));


--
-- Name: brands_name_normalized; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE UNIQUE INDEX brands_name_normalized ON sql_reference_55.brands USING btree (lower(btrim(name)));


--
-- Name: client_rentals_time; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE INDEX client_rentals_time ON sql_reference_55.rentals USING btree (user_id, start_time DESC, id DESC);


--
-- Name: models_name_normalized; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE UNIQUE INDEX models_name_normalized ON sql_reference_55.models USING btree (brand_id, lower(btrim(name)));


--
-- Name: monthly_revenue_month; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE UNIQUE INDEX monthly_revenue_month ON sql_reference_55.mv_monthly_revenue USING btree (month);


--
-- Name: one_active_client; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE UNIQUE INDEX one_active_client ON sql_reference_55.rentals USING btree (user_id) WHERE (status = 'active'::text);


--
-- Name: one_active_vehicle; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE UNIQUE INDEX one_active_vehicle ON sql_reference_55.rentals USING btree (vehicle_id) WHERE (status = 'active'::text);


--
-- Name: one_open_maintenance; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE UNIQUE INDEX one_open_maintenance ON sql_reference_55.maintenance USING btree (vehicle_id) WHERE (closed_at IS NULL);


--
-- Name: one_successful_payment; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE UNIQUE INDEX one_successful_payment ON sql_reference_55.payments USING btree (rental_id) WHERE (status = 'succeeded'::text);


--
-- Name: successful_payments_time; Type: INDEX; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE INDEX successful_payments_time ON sql_reference_55.payments USING btree (attempted_at) INCLUDE (amount, rental_id) WHERE (status = 'succeeded'::text);


--
-- Name: rentals rentals_audit; Type: TRIGGER; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TRIGGER rentals_audit AFTER INSERT OR DELETE OR UPDATE ON sql_reference_55.rentals FOR EACH ROW EXECUTE FUNCTION sql_reference_55.record_entity_audit();


--
-- Name: rentals rentals_completed_immutable; Type: TRIGGER; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TRIGGER rentals_completed_immutable BEFORE DELETE OR UPDATE ON sql_reference_55.rentals FOR EACH ROW EXECUTE FUNCTION sql_reference_55.protect_completed_rental();


--
-- Name: vehicles vehicles_audit; Type: TRIGGER; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TRIGGER vehicles_audit AFTER INSERT OR DELETE OR UPDATE ON sql_reference_55.vehicles FOR EACH ROW EXECUTE FUNCTION sql_reference_55.record_entity_audit();


--
-- Name: vehicles vehicles_odometer_monotonic; Type: TRIGGER; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TRIGGER vehicles_odometer_monotonic BEFORE UPDATE ON sql_reference_55.vehicles FOR EACH ROW EXECUTE FUNCTION sql_reference_55.prevent_odometer_decrease();


--
-- Name: users verification_user_audit; Type: TRIGGER; Schema: sql_reference_55; Owner: carsharing_owner
--

CREATE TRIGGER verification_user_audit AFTER UPDATE ON sql_reference_55.users FOR EACH ROW EXECUTE FUNCTION sql_reference_55.record_verification_audit();


--
-- Name: driving_licenses driving_licenses_user_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.driving_licenses
    ADD CONSTRAINT driving_licenses_user_id_fkey FOREIGN KEY (user_id) REFERENCES sql_reference_55.users(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: license_categories license_categories_license_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.license_categories
    ADD CONSTRAINT license_categories_license_id_fkey FOREIGN KEY (license_id) REFERENCES sql_reference_55.driving_licenses(id) ON UPDATE RESTRICT ON DELETE CASCADE;


--
-- Name: maintenance maintenance_closed_by_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.maintenance
    ADD CONSTRAINT maintenance_closed_by_fkey FOREIGN KEY (closed_by) REFERENCES sql_reference_55.users(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: maintenance maintenance_opened_by_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.maintenance
    ADD CONSTRAINT maintenance_opened_by_fkey FOREIGN KEY (opened_by) REFERENCES sql_reference_55.users(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: maintenance maintenance_source_rental_id_vehicle_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.maintenance
    ADD CONSTRAINT maintenance_source_rental_id_vehicle_id_fkey FOREIGN KEY (source_rental_id, vehicle_id) REFERENCES sql_reference_55.rentals(id, vehicle_id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: maintenance maintenance_vehicle_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.maintenance
    ADD CONSTRAINT maintenance_vehicle_id_fkey FOREIGN KEY (vehicle_id) REFERENCES sql_reference_55.vehicles(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: models models_brand_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.models
    ADD CONSTRAINT models_brand_id_fkey FOREIGN KEY (brand_id) REFERENCES sql_reference_55.brands(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: payments payments_rental_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.payments
    ADD CONSTRAINT payments_rental_id_fkey FOREIGN KEY (rental_id) REFERENCES sql_reference_55.rentals(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: rental_services rental_services_rental_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rental_services
    ADD CONSTRAINT rental_services_rental_id_fkey FOREIGN KEY (rental_id) REFERENCES sql_reference_55.rentals(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: rental_services rental_services_service_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rental_services
    ADD CONSTRAINT rental_services_service_id_fkey FOREIGN KEY (service_id) REFERENCES sql_reference_55.services(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: rentals rentals_tariff_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rentals
    ADD CONSTRAINT rentals_tariff_id_fkey FOREIGN KEY (tariff_id) REFERENCES sql_reference_55.tariffs(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: rentals rentals_user_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rentals
    ADD CONSTRAINT rentals_user_id_fkey FOREIGN KEY (user_id) REFERENCES sql_reference_55.users(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: rentals rentals_vehicle_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.rentals
    ADD CONSTRAINT rentals_vehicle_id_fkey FOREIGN KEY (vehicle_id) REFERENCES sql_reference_55.vehicles(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: user_promocodes user_promocodes_promocode_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.user_promocodes
    ADD CONSTRAINT user_promocodes_promocode_id_fkey FOREIGN KEY (promocode_id) REFERENCES sql_reference_55.promocodes(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: user_promocodes user_promocodes_rental_id_user_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.user_promocodes
    ADD CONSTRAINT user_promocodes_rental_id_user_id_fkey FOREIGN KEY (rental_id, user_id) REFERENCES sql_reference_55.rentals(id, user_id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: user_promocodes user_promocodes_user_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.user_promocodes
    ADD CONSTRAINT user_promocodes_user_id_fkey FOREIGN KEY (user_id) REFERENCES sql_reference_55.users(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: users users_decision_by_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.users
    ADD CONSTRAINT users_decision_by_fkey FOREIGN KEY (decision_by) REFERENCES sql_reference_55.users(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: vehicles vehicles_model_id_fkey; Type: FK CONSTRAINT; Schema: sql_reference_55; Owner: carsharing_owner
--

ALTER TABLE ONLY sql_reference_55.vehicles
    ADD CONSTRAINT vehicles_model_id_fkey FOREIGN KEY (model_id) REFERENCES sql_reference_55.models(id) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: SCHEMA sql_reference_55; Type: ACL; Schema: -; Owner: carsharing_owner
--

GRANT USAGE ON SCHEMA sql_reference_55 TO carsharing_api;


--
-- Name: FUNCTION prevent_odometer_decrease(); Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

REVOKE ALL ON FUNCTION sql_reference_55.prevent_odometer_decrease() FROM PUBLIC;


--
-- Name: FUNCTION protect_completed_rental(); Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

REVOKE ALL ON FUNCTION sql_reference_55.protect_completed_rental() FROM PUBLIC;


--
-- Name: FUNCTION record_entity_audit(); Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

REVOKE ALL ON FUNCTION sql_reference_55.record_entity_audit() FROM PUBLIC;


--
-- Name: FUNCTION record_verification_audit(); Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

REVOKE ALL ON FUNCTION sql_reference_55.record_verification_audit() FROM PUBLIC;


--
-- Name: FUNCTION report_analytics(actor bigint, report_id integer, p_from timestamp with time zone, p_to timestamp with time zone, minimum bigint); Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

REVOKE ALL ON FUNCTION sql_reference_55.report_analytics(actor bigint, report_id integer, p_from timestamp with time zone, p_to timestamp with time zone, minimum bigint) FROM PUBLIC;
GRANT ALL ON FUNCTION sql_reference_55.report_analytics(actor bigint, report_id integer, p_from timestamp with time zone, p_to timestamp with time zone, minimum bigint) TO carsharing_api;


--
-- Name: FUNCTION report_current_debts(p_actor_id bigint); Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

REVOKE ALL ON FUNCTION sql_reference_55.report_current_debts(p_actor_id bigint) FROM PUBLIC;
GRANT ALL ON FUNCTION sql_reference_55.report_current_debts(p_actor_id bigint) TO carsharing_api;


--
-- Name: FUNCTION report_monthly_revenue(p_actor_id bigint, p_from timestamp with time zone, p_to timestamp with time zone); Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

REVOKE ALL ON FUNCTION sql_reference_55.report_monthly_revenue(p_actor_id bigint, p_from timestamp with time zone, p_to timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION sql_reference_55.report_monthly_revenue(p_actor_id bigint, p_from timestamp with time zone, p_to timestamp with time zone) TO carsharing_api;


--
-- Name: TABLE users; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.full_name; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(full_name) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.phone; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(phone) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.email; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(email) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.birth_date; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(birth_date) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.password_hash; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(password_hash) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.verification_status; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(verification_status) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.review_version; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(review_version) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.review_submitted_at; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(review_submitted_at) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.decision_by; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(decision_by) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.decision_at; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(decision_at) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: COLUMN users.decision_reason; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(decision_reason) ON TABLE sql_reference_55.users TO carsharing_api;


--
-- Name: FUNCTION verification_audit_state(p_user sql_reference_55.users); Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

REVOKE ALL ON FUNCTION sql_reference_55.verification_audit_state(p_user sql_reference_55.users) FROM PUBLIC;


--
-- Name: TABLE brands; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT,DELETE ON TABLE sql_reference_55.brands TO carsharing_api;


--
-- Name: COLUMN brands.name; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(name),UPDATE(name) ON TABLE sql_reference_55.brands TO carsharing_api;


--
-- Name: TABLE driving_licenses; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.driving_licenses TO carsharing_api;


--
-- Name: COLUMN driving_licenses.user_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT(user_id),INSERT(user_id) ON TABLE sql_reference_55.driving_licenses TO carsharing_api;


--
-- Name: COLUMN driving_licenses.driving_license_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(driving_license_id),UPDATE(driving_license_id) ON TABLE sql_reference_55.driving_licenses TO carsharing_api;


--
-- Name: COLUMN driving_licenses.issue_date; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(issue_date),UPDATE(issue_date) ON TABLE sql_reference_55.driving_licenses TO carsharing_api;


--
-- Name: COLUMN driving_licenses.expiration_date; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(expiration_date),UPDATE(expiration_date) ON TABLE sql_reference_55.driving_licenses TO carsharing_api;


--
-- Name: TABLE license_categories; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT,INSERT,DELETE ON TABLE sql_reference_55.license_categories TO carsharing_api;


--
-- Name: COLUMN license_categories.category; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(category) ON TABLE sql_reference_55.license_categories TO carsharing_api;


--
-- Name: TABLE lock_driving_licenses; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.lock_driving_licenses TO carsharing_api;


--
-- Name: COLUMN lock_driving_licenses.lock_only; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(lock_only) ON TABLE sql_reference_55.lock_driving_licenses TO carsharing_api;


--
-- Name: TABLE lock_license_categories; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.lock_license_categories TO carsharing_api;


--
-- Name: COLUMN lock_license_categories.lock_only; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(lock_only) ON TABLE sql_reference_55.lock_license_categories TO carsharing_api;


--
-- Name: TABLE models; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT,DELETE ON TABLE sql_reference_55.models TO carsharing_api;


--
-- Name: COLUMN models.brand_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(brand_id),UPDATE(brand_id) ON TABLE sql_reference_55.models TO carsharing_api;


--
-- Name: COLUMN models.name; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(name),UPDATE(name) ON TABLE sql_reference_55.models TO carsharing_api;


--
-- Name: COLUMN models.category; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(category),UPDATE(category) ON TABLE sql_reference_55.models TO carsharing_api;


--
-- Name: TABLE lock_models; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.lock_models TO carsharing_api;


--
-- Name: COLUMN lock_models.lock_only; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(lock_only) ON TABLE sql_reference_55.lock_models TO carsharing_api;


--
-- Name: TABLE promocodes; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT,DELETE ON TABLE sql_reference_55.promocodes TO carsharing_api;


--
-- Name: COLUMN promocodes.code; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(code),UPDATE(code) ON TABLE sql_reference_55.promocodes TO carsharing_api;


--
-- Name: COLUMN promocodes.percent; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(percent),UPDATE(percent) ON TABLE sql_reference_55.promocodes TO carsharing_api;


--
-- Name: COLUMN promocodes.valid_from; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(valid_from),UPDATE(valid_from) ON TABLE sql_reference_55.promocodes TO carsharing_api;


--
-- Name: COLUMN promocodes.valid_until; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(valid_until),UPDATE(valid_until) ON TABLE sql_reference_55.promocodes TO carsharing_api;


--
-- Name: COLUMN promocodes.enabled; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(enabled),UPDATE(enabled) ON TABLE sql_reference_55.promocodes TO carsharing_api;


--
-- Name: TABLE lock_promocodes; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.lock_promocodes TO carsharing_api;


--
-- Name: COLUMN lock_promocodes.lock_only; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(lock_only) ON TABLE sql_reference_55.lock_promocodes TO carsharing_api;


--
-- Name: TABLE services; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT,DELETE ON TABLE sql_reference_55.services TO carsharing_api;


--
-- Name: COLUMN services.name; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(name),UPDATE(name) ON TABLE sql_reference_55.services TO carsharing_api;


--
-- Name: COLUMN services.price; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(price),UPDATE(price) ON TABLE sql_reference_55.services TO carsharing_api;


--
-- Name: COLUMN services.enabled; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(enabled),UPDATE(enabled) ON TABLE sql_reference_55.services TO carsharing_api;


--
-- Name: TABLE lock_services; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.lock_services TO carsharing_api;


--
-- Name: COLUMN lock_services.lock_only; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(lock_only) ON TABLE sql_reference_55.lock_services TO carsharing_api;


--
-- Name: TABLE tariffs; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT,DELETE ON TABLE sql_reference_55.tariffs TO carsharing_api;


--
-- Name: COLUMN tariffs.name; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(name),UPDATE(name) ON TABLE sql_reference_55.tariffs TO carsharing_api;


--
-- Name: COLUMN tariffs.billing_mode; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(billing_mode),UPDATE(billing_mode) ON TABLE sql_reference_55.tariffs TO carsharing_api;


--
-- Name: COLUMN tariffs.unit_rate; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(unit_rate),UPDATE(unit_rate) ON TABLE sql_reference_55.tariffs TO carsharing_api;


--
-- Name: COLUMN tariffs.enabled; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(enabled),UPDATE(enabled) ON TABLE sql_reference_55.tariffs TO carsharing_api;


--
-- Name: TABLE lock_tariffs; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.lock_tariffs TO carsharing_api;


--
-- Name: COLUMN lock_tariffs.lock_only; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(lock_only) ON TABLE sql_reference_55.lock_tariffs TO carsharing_api;


--
-- Name: TABLE lock_users; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.lock_users TO carsharing_api;


--
-- Name: COLUMN lock_users.lock_only; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(lock_only) ON TABLE sql_reference_55.lock_users TO carsharing_api;


--
-- Name: TABLE maintenance; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.vehicle_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(vehicle_id) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.opened_by; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(opened_by) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.closed_by; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(closed_by),UPDATE(closed_by) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.source_rental_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(source_rental_id) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.origin; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(origin) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.reason; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(reason) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.opened_at; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(opened_at) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.closed_at; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(closed_at),UPDATE(closed_at) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.open_key; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(open_key) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.close_key; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(close_key),UPDATE(close_key) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.close_km; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(close_km),UPDATE(close_km) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: COLUMN maintenance.close_fuel; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(close_fuel),UPDATE(close_fuel) ON TABLE sql_reference_55.maintenance TO carsharing_api;


--
-- Name: TABLE payments; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.payments TO carsharing_api;


--
-- Name: COLUMN payments.rental_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(rental_id) ON TABLE sql_reference_55.payments TO carsharing_api;


--
-- Name: COLUMN payments.amount; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(amount) ON TABLE sql_reference_55.payments TO carsharing_api;


--
-- Name: COLUMN payments.status; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(status) ON TABLE sql_reference_55.payments TO carsharing_api;


--
-- Name: COLUMN payments.attempted_at; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(attempted_at) ON TABLE sql_reference_55.payments TO carsharing_api;


--
-- Name: COLUMN payments.request_key; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(request_key) ON TABLE sql_reference_55.payments TO carsharing_api;


--
-- Name: TABLE mv_monthly_revenue; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.mv_monthly_revenue TO carsharing_api;


--
-- Name: TABLE payment_simulator_config; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.payment_simulator_config TO carsharing_api;


--
-- Name: TABLE rental_services; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.rental_services TO carsharing_api;


--
-- Name: COLUMN rental_services.rental_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(rental_id) ON TABLE sql_reference_55.rental_services TO carsharing_api;


--
-- Name: COLUMN rental_services.service_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(service_id) ON TABLE sql_reference_55.rental_services TO carsharing_api;


--
-- Name: COLUMN rental_services.unit_price; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(unit_price) ON TABLE sql_reference_55.rental_services TO carsharing_api;


--
-- Name: TABLE rentals; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.user_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(user_id) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.vehicle_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(vehicle_id) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.tariff_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(tariff_id) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.start_time; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(start_time) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.end_time; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(end_time),UPDATE(end_time) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.status; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(status),UPDATE(status) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.start_km; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(start_km) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.end_km; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(end_km),UPDATE(end_km) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.distance_km; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(distance_km),UPDATE(distance_km) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.start_fuel; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(start_fuel) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.end_fuel; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(end_fuel),UPDATE(end_fuel) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.billing_mode; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(billing_mode) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.unit_rate; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(unit_rate) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.discount_pct; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(discount_pct) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.price; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(price),UPDATE(price) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.start_key; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(start_key) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.finish_key; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(finish_key),UPDATE(finish_key) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.start_payload; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(start_payload) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN rentals.finish_payload; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(finish_payload),UPDATE(finish_payload) ON TABLE sql_reference_55.rentals TO carsharing_api;


--
-- Name: COLUMN schema_migrations.version; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT(version) ON TABLE sql_reference_55.schema_migrations TO carsharing_api;


--
-- Name: TABLE user_promocodes; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.user_promocodes TO carsharing_api;


--
-- Name: COLUMN user_promocodes.user_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(user_id) ON TABLE sql_reference_55.user_promocodes TO carsharing_api;


--
-- Name: COLUMN user_promocodes.promocode_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(promocode_id) ON TABLE sql_reference_55.user_promocodes TO carsharing_api;


--
-- Name: COLUMN user_promocodes.assigned_at; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(assigned_at) ON TABLE sql_reference_55.user_promocodes TO carsharing_api;


--
-- Name: COLUMN user_promocodes.rental_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(rental_id) ON TABLE sql_reference_55.user_promocodes TO carsharing_api;


--
-- Name: COLUMN user_promocodes.used_at; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT UPDATE(used_at) ON TABLE sql_reference_55.user_promocodes TO carsharing_api;


--
-- Name: TABLE vehicles; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT,DELETE ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT(id) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.model_id; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT(model_id),INSERT(model_id),UPDATE(model_id) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.license_plate_number; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(license_plate_number),UPDATE(license_plate_number) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.vin; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(vin),UPDATE(vin) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.manufacture_year; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(manufacture_year),UPDATE(manufacture_year) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.fuel_type; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(fuel_type),UPDATE(fuel_type) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.fuel_level; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT(fuel_level),INSERT(fuel_level),UPDATE(fuel_level) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.kilometrage; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT(kilometrage),INSERT(kilometrage),UPDATE(kilometrage) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.status; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT(status),INSERT(status),UPDATE(status) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: COLUMN vehicles.commissioned_at; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT INSERT(commissioned_at) ON TABLE sql_reference_55.vehicles TO carsharing_api;


--
-- Name: TABLE v_available_vehicles; Type: ACL; Schema: sql_reference_55; Owner: carsharing_owner
--

GRANT SELECT ON TABLE sql_reference_55.v_available_vehicles TO carsharing_api;


--
-- Name: mv_monthly_revenue; Type: MATERIALIZED VIEW DATA; Schema: sql_reference_55; Owner: carsharing_owner
--

REFRESH MATERIALIZED VIEW sql_reference_55.mv_monthly_revenue;


--
-- PostgreSQL database dump complete
--


