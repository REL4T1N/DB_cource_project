-- Расчёт использует стартовые снимки аренды и не обращается к таблицам.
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

-- Права вызывающего: API берёт actor_id из проверенного токена.
-- Для P0001 поле MESSAGE содержит код API, DETAIL — JSON с именем входного поля.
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
    -- Все операции с клиентом сначала блокируют его строку.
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
        -- Поиск определяет только ID; изменяемое состояние перечитывается под блокировкой ниже.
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
        -- Время берётся по часам БД после ожидания всех блокировок, дата сеанса не используется.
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
    -- Ответ восстанавливает исходный старт, включая статус active после завершения поездки.
    RETURN QUERY SELECT trip.id,'active'::text,trip.start_time,trip.start_km,trip.start_fuel::smallint,
        trip.vehicle_id,trip.tariff_id,trip.billing_mode::text,trip.unit_rate::numeric,trip.discount_pct,
        coalesce((SELECT jsonb_agg(jsonb_build_object('service_id',rs.service_id,'unit_price',rs.unit_price)
                                  ORDER BY rs.service_id) FROM rental_services rs WHERE rs.rental_id=trip.id),'[]'::jsonb);
END;
$$;

-- Режим меняет только владелец БД или явно уполномоченная служебная роль.
CREATE TABLE IF NOT EXISTS payment_simulator_config (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    decline boolean NOT NULL DEFAULT false
);
INSERT INTO payment_simulator_config(singleton) VALUES(true) ON CONFLICT DO NOTHING;
REVOKE ALL ON payment_simulator_config FROM PUBLIC;

-- Стандартное SQL-тело связывает таблицу при создании, исключая подмену search_path.
-- Повышенные права позволяют только прочитать режим, но не изменить его.
CREATE OR REPLACE FUNCTION simulate_payment(amount numeric) RETURNS text
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog
BEGIN ATOMIC
    SELECT CASE WHEN amount = 0 OR NOT decline THEN 'succeeded' ELSE 'failed' END
    FROM payment_simulator_config WHERE singleton;
END;

CREATE OR REPLACE FUNCTION finish_rental(
    actor_id bigint, rental_id bigint, end_km integer, end_fuel smallint, request_key uuid
) RETURNS TABLE (
    finished_rental_id bigint, status text, end_time timestamptz, final_km integer,
    final_fuel smallint, distance_km integer, price numeric, payment_id bigint,
    payment_status text, debt numeric, vehicle_status text, maintenance_id bigint
)
LANGUAGE plpgsql AS $$
#variable_conflict use_variable
DECLARE
    client_row users%ROWTYPE;
    trip rentals%ROWTYPE;
    previous rentals%ROWTYPE;
    car vehicles%ROWTYPE;
    payment payments%ROWTYPE;
    payload jsonb := jsonb_build_object('end_km',end_km,'end_fuel',end_fuel);
    finished timestamptz;
    total numeric;
BEGIN
    SELECT u.* INTO client_row FROM users u WHERE u.id=actor_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"actor_id"}';
    END IF;
    IF client_row.role <> 'client' THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN', DETAIL='{"field":"actor_id"}';
    END IF;
    SELECT r.* INTO trip FROM rentals r WHERE r.id=rental_id AND r.user_id=actor_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"rental_id"}';
    END IF;
    IF request_key IS NULL THEN
        RAISE EXCEPTION USING MESSAGE='REQUEST_KEY_REQUIRED', DETAIL='{"field":"request_key"}';
    END IF;
    SELECT r.* INTO previous FROM rentals r WHERE r.user_id=actor_id AND r.finish_key=request_key;
    IF FOUND THEN
        IF previous.id <> rental_id OR previous.finish_payload IS DISTINCT FROM payload THEN
            RAISE EXCEPTION USING MESSAGE='KEY_REUSED', DETAIL='{"field":"request_key"}';
        END IF;
        trip := previous;
    ELSE
        -- До блокировки известен только ID машины; состояния перечитываются под блокировками.
        SELECT v.* INTO car FROM vehicles v WHERE v.id=trip.vehicle_id FOR UPDATE;
        SELECT r.* INTO trip FROM rentals r WHERE r.id=rental_id AND r.user_id=actor_id FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"rental_id"}';
        END IF;
        IF trip.status <> 'active' THEN
            RAISE EXCEPTION USING MESSAGE='ALREADY_CLOSED', DETAIL='{"field":"rental_id"}';
        END IF;
        IF car.status <> 'rented' OR EXISTS(SELECT FROM maintenance m WHERE m.vehicle_id=car.id AND m.closed_at IS NULL) THEN
            RAISE EXCEPTION USING MESSAGE='VEHICLE_UNAVAILABLE', DETAIL='{"field":"vehicle_id"}';
        END IF;
        IF end_km IS NULL OR end_km < greatest(trip.start_km,car.kilometrage) THEN
            RAISE EXCEPTION USING MESSAGE='INVALID_ODOMETER', DETAIL='{"field":"end_km"}';
        END IF;
        IF end_fuel IS NULL OR end_fuel NOT BETWEEN 0 AND 100 THEN
            RAISE EXCEPTION USING MESSAGE='INVALID_FUEL', DETAIL='{"field":"end_fuel"}';
        END IF;
        finished := clock_timestamp();
        total := calculate_price(extract(epoch FROM finished-trip.start_time),end_km-trip.start_km,
            trip.billing_mode,trip.unit_rate,trip.discount_pct,
            coalesce((SELECT sum(rs.unit_price) FROM rental_services rs WHERE rs.rental_id=trip.id),0));
        PERFORM set_config('app.actor_id',actor_id::text,true);
        UPDATE rentals r SET status='completed',end_time=finished,end_km=finish_rental.end_km,
            end_fuel=finish_rental.end_fuel,distance_km=finish_rental.end_km-r.start_km,
            price=total,finish_key=request_key,finish_payload=payload WHERE r.id=trip.id RETURNING r.* INTO trip;
        INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
            VALUES(trip.id,total,simulate_payment(total),finished,request_key);
        UPDATE vehicles v SET kilometrage=end_km,fuel_level=end_fuel,
            status=CASE WHEN end_fuel < 15 THEN 'maintenance' ELSE 'available' END WHERE v.id=car.id;
        IF end_fuel < 15 THEN
            INSERT INTO maintenance(vehicle_id,source_rental_id,origin,reason,opened_at)
                VALUES(car.id,trip.id,'auto_low_fuel','low_fuel',finished);
        END IF;
    END IF;
    -- Исходный ответ не зависит от последующих оплат, заправок и поездок.
    SELECT p.* INTO STRICT payment FROM payments p WHERE p.rental_id=trip.id AND p.request_key=trip.finish_key;
    RETURN QUERY SELECT trip.id,'completed'::text,trip.end_time,trip.end_km,trip.end_fuel::smallint,
        trip.distance_km,trip.price::numeric,payment.id,payment.status,
        CASE WHEN payment.status='succeeded' THEN 0::numeric ELSE trip.price::numeric END,
        CASE WHEN trip.end_fuel < 15 THEN 'maintenance' ELSE 'available' END,
        (SELECT m.id FROM maintenance m WHERE m.source_rental_id=trip.id);
END;
$$;

CREATE OR REPLACE FUNCTION retry_payment(actor_id bigint, rental_id bigint, request_key uuid)
RETURNS TABLE (payment_id bigint, paid_rental_id bigint, amount numeric, status text,
               attempted_at timestamptz, debt numeric)
LANGUAGE plpgsql AS $$
#variable_conflict use_variable
DECLARE
    client_row users%ROWTYPE;
    trip rentals%ROWTYPE;
    payment payments%ROWTYPE;
    owed numeric;
BEGIN
    SELECT u.* INTO client_row FROM users u WHERE u.id=actor_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"actor_id"}';
    END IF;
    IF client_row.role <> 'client' THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN', DETAIL='{"field":"actor_id"}';
    END IF;
    SELECT r.* INTO trip FROM rentals r WHERE r.id=rental_id AND r.user_id=actor_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"rental_id"}';
    END IF;
    IF request_key IS NULL THEN
        RAISE EXCEPTION USING MESSAGE='REQUEST_KEY_REQUIRED', DETAIL='{"field":"request_key"}';
    END IF;
    SELECT p.* INTO payment FROM payments p WHERE p.rental_id=rental_id AND p.request_key=request_key;
    IF NOT FOUND THEN
        IF trip.status <> 'completed' THEN
            RAISE EXCEPTION USING MESSAGE='RENTAL_NOT_COMPLETED', DETAIL='{"field":"rental_id"}';
        END IF;
        owed := trip.price-coalesce((SELECT sum(p.amount) FROM payments p WHERE p.rental_id=trip.id AND p.status='succeeded'),0);
        IF owed <= 0 THEN
            RAISE EXCEPTION USING MESSAGE='ALREADY_PAID', DETAIL='{"field":"rental_id"}';
        END IF;
        PERFORM set_config('app.actor_id',actor_id::text,true);
        INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
            VALUES(trip.id,owed,simulate_payment(owed),clock_timestamp(),request_key) RETURNING * INTO payment;
    END IF;
    -- Каждая попытка списывает весь долг; failed сохраняет именно долг этой попытки.
    RETURN QUERY SELECT payment.id,trip.id,payment.amount::numeric,payment.status,payment.attempted_at,
        CASE WHEN payment.status='succeeded' THEN 0::numeric ELSE payment.amount::numeric END;
END;
$$;

CREATE OR REPLACE FUNCTION open_maintenance(actor_id bigint, vehicle_id bigint, reason text, request_key uuid)
RETURNS TABLE (maintenance_id bigint, selected_vehicle_id bigint, origin text, saved_reason text,
               opened_at timestamptz, vehicle_status text)
LANGUAGE plpgsql AS $$
#variable_conflict use_variable
DECLARE
    actor users%ROWTYPE;
    car vehicles%ROWTYPE;
    job maintenance%ROWTYPE;
    normalized_reason text := btrim(reason);
BEGIN
    SELECT u.* INTO actor FROM users u WHERE u.id=actor_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"actor_id"}';
    END IF;
    IF actor.role <> 'admin' THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN', DETAIL='{"field":"actor_id"}';
    END IF;
    IF request_key IS NULL THEN
        RAISE EXCEPTION USING MESSAGE='REQUEST_KEY_REQUIRED', DETAIL='{"field":"request_key"}';
    END IF;
    SELECT m.* INTO job FROM maintenance m WHERE m.opened_by=actor_id AND m.open_key=request_key;
    IF FOUND THEN
        IF job.vehicle_id IS DISTINCT FROM vehicle_id OR job.reason IS DISTINCT FROM normalized_reason THEN
            RAISE EXCEPTION USING MESSAGE='KEY_REUSED', DETAIL='{"field":"request_key"}';
        END IF;
    ELSE
        SELECT v.* INTO car FROM vehicles v WHERE v.id=vehicle_id FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"vehicle_id"}';
        END IF;
        -- Запрос с тем же ключом мог завершиться за время ожидания машины.
        SELECT m.* INTO job FROM maintenance m WHERE m.opened_by=actor_id AND m.open_key=request_key;
        IF FOUND THEN
            IF job.vehicle_id IS DISTINCT FROM vehicle_id OR job.reason IS DISTINCT FROM normalized_reason THEN
                RAISE EXCEPTION USING MESSAGE='KEY_REUSED', DETAIL='{"field":"request_key"}';
            END IF;
        ELSE
            IF car.status <> 'available'
               OR EXISTS(SELECT FROM rentals r WHERE r.vehicle_id=vehicle_id AND r.status='active')
               OR EXISTS(SELECT FROM maintenance m WHERE m.vehicle_id=vehicle_id AND m.closed_at IS NULL) THEN
                RAISE EXCEPTION USING MESSAGE='VEHICLE_UNAVAILABLE', DETAIL='{"field":"vehicle_id"}';
            END IF;
            IF normalized_reason IS NULL OR normalized_reason='' THEN
                RAISE EXCEPTION USING MESSAGE='REASON_REQUIRED', DETAIL='{"field":"reason"}';
            END IF;
            PERFORM set_config('app.actor_id',actor_id::text,true);
            INSERT INTO maintenance(vehicle_id,opened_by,origin,reason,opened_at,open_key)
                VALUES(vehicle_id,actor_id,'manual',normalized_reason,clock_timestamp(),request_key) RETURNING * INTO job;
            UPDATE vehicles v SET status='maintenance' WHERE v.id=vehicle_id;
        END IF;
    END IF;
    RETURN QUERY SELECT job.id,job.vehicle_id,job.origin,job.reason,job.opened_at,'maintenance'::text;
END;
$$;

CREATE OR REPLACE FUNCTION close_maintenance(
    actor_id bigint, maintenance_id bigint, end_km integer, end_fuel smallint, request_key uuid
) RETURNS TABLE (closed_maintenance_id bigint, vehicle_id bigint, closed_at timestamptz,
                 close_km integer, close_fuel smallint, vehicle_status text)
LANGUAGE plpgsql AS $$
#variable_conflict use_variable
DECLARE
    actor users%ROWTYPE;
    job maintenance%ROWTYPE;
    previous maintenance%ROWTYPE;
    car vehicles%ROWTYPE;
BEGIN
    SELECT u.* INTO actor FROM users u WHERE u.id=actor_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"actor_id"}';
    END IF;
    IF actor.role <> 'admin' THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN', DETAIL='{"field":"actor_id"}';
    END IF;
    IF request_key IS NULL THEN
        RAISE EXCEPTION USING MESSAGE='REQUEST_KEY_REQUIRED', DETAIL='{"field":"request_key"}';
    END IF;
    SELECT m.* INTO previous FROM maintenance m WHERE m.closed_by=actor_id AND m.close_key=request_key;
    IF FOUND THEN
        IF previous.id IS DISTINCT FROM maintenance_id OR previous.close_km IS DISTINCT FROM end_km
           OR previous.close_fuel IS DISTINCT FROM end_fuel THEN
            RAISE EXCEPTION USING MESSAGE='KEY_REUSED', DETAIL='{"field":"request_key"}';
        END IF;
        job := previous;
    ELSE
        SELECT m.* INTO job FROM maintenance m WHERE m.id=maintenance_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"maintenance_id"}';
        END IF;
        SELECT v.* INTO car FROM vehicles v WHERE v.id=job.vehicle_id FOR UPDATE;
        SELECT m.* INTO job FROM maintenance m WHERE m.id=maintenance_id FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING MESSAGE='NOT_FOUND', DETAIL='{"field":"maintenance_id"}';
        END IF;
        -- Повтор проверяется снова после ожидания конкурентного закрытия.
        SELECT m.* INTO previous FROM maintenance m WHERE m.closed_by=actor_id AND m.close_key=request_key;
        IF FOUND THEN
            IF previous.id IS DISTINCT FROM maintenance_id OR previous.close_km IS DISTINCT FROM end_km
               OR previous.close_fuel IS DISTINCT FROM end_fuel THEN
                RAISE EXCEPTION USING MESSAGE='KEY_REUSED', DETAIL='{"field":"request_key"}';
            END IF;
            job := previous;
        ELSE
            IF job.closed_at IS NOT NULL THEN
                RAISE EXCEPTION USING MESSAGE='ALREADY_CLOSED', DETAIL='{"field":"maintenance_id"}';
            END IF;
            IF car.status <> 'maintenance' OR EXISTS(SELECT FROM rentals r WHERE r.vehicle_id=car.id AND r.status='active') THEN
                RAISE EXCEPTION USING MESSAGE='VEHICLE_UNAVAILABLE', DETAIL='{"field":"vehicle_id"}';
            END IF;
            IF end_km IS NULL OR end_km < car.kilometrage THEN
                RAISE EXCEPTION USING MESSAGE='INVALID_ODOMETER', DETAIL='{"field":"end_km"}';
            END IF;
            IF end_fuel IS NULL OR end_fuel NOT BETWEEN 0 AND 100 THEN
                RAISE EXCEPTION USING MESSAGE='INVALID_FUEL', DETAIL='{"field":"end_fuel"}';
            END IF;
            IF end_fuel < 15 THEN
                RAISE EXCEPTION USING MESSAGE='FUEL_TOO_LOW', DETAIL='{"field":"end_fuel"}';
            END IF;
            PERFORM set_config('app.actor_id',actor_id::text,true);
            UPDATE maintenance m SET closed_by=actor_id,closed_at=clock_timestamp(),close_key=request_key,
                close_km=end_km,close_fuel=end_fuel WHERE m.id=maintenance_id RETURNING m.* INTO job;
            UPDATE vehicles v SET status='available',kilometrage=end_km,fuel_level=end_fuel WHERE v.id=car.id;
        END IF;
    END IF;
    RETURN QUERY SELECT job.id,job.vehicle_id,job.closed_at,job.close_km,job.close_fuel::smallint,'available'::text;
END;
$$;
