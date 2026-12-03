-- Число поездок задаёт trip_count, начальное значение генератора — fixture_seed. Загружать в пустую базу после миграций.
SELECT pg_advisory_xact_lock(7812510601);
DO $$
DECLARE rel text; occupied boolean;
BEGIN
    FOREACH rel IN ARRAY ARRAY['users','brands','models','vehicles','tariffs','services','promocodes',
        'driving_licenses','license_categories','rentals','rental_services','payments','user_promocodes','maintenance'] LOOP
        EXECUTE format('SELECT EXISTS (SELECT FROM %I LIMIT 1)',rel) INTO occupied;
        IF occupied THEN RAISE EXCEPTION 'Fixture requires an empty database: %',rel; END IF;
    END LOOP;
END $$;

INSERT INTO users (full_name,phone,email,birth_date,password_hash,role,verification_status)
VALUES ('Администратор демонстрации','+79990000000','admin@fixture.test','1990-01-01', :'fixture_hash','admin',NULL);
INSERT INTO users (full_name,phone,email,birth_date,password_hash,verification_status,
    review_version,review_submitted_at,decision_at,decision_by)
SELECT 'Клиент '||g, '+7999'||lpad(g::text,7,'0'), 'client'||g||'@fixture.test',
       date '1985-01-01'+g, :'fixture_hash', 'verified',2,'2023-01-04','2023-01-05',
       (SELECT id FROM users WHERE role='admin')
FROM generate_series(1,101) g;
INSERT INTO driving_licenses(user_id,driving_license_id,issue_date,expiration_date)
SELECT id, 'DL-'||id,'2020-01-01','2035-01-01' FROM users WHERE role='client';
INSERT INTO license_categories SELECT id,'B' FROM driving_licenses;
INSERT INTO brands(name) VALUES ('Lada'),('Kia'),('Renault');
INSERT INTO models(brand_id,name,category)
SELECT id, CASE name WHEN 'Lada' THEN 'Vesta' WHEN 'Kia' THEN 'Rio' ELSE 'Logan' END,'B' FROM brands;
INSERT INTO tariffs(name,billing_mode,unit_rate) VALUES ('Минута','minute',10),('Километр','km',4);
INSERT INTO services(name,price) VALUES ('Детское кресло',80),('Дополнительное оборудование',50);
INSERT INTO promocodes(code,percent,valid_from,valid_until) VALUES ('FIRST10',10,'2024-01-01','2034-01-01');
INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,fuel_level,kilometrage,status,commissioned_at)
SELECT (SELECT id FROM models ORDER BY id OFFSET ((g-1)%3) LIMIT 1),
       'DEMO'||g, lpad(g::text,17,'0'),2022,'petrol',70,0,'available','2024-01-01'
FROM generate_series(1,32) g;

-- Заранее задаём особые случаи для допуска клиентов и справочников, чтобы они встречались при любом спросе.
UPDATE users SET verification_status='pending',review_version=0,review_submitted_at=NULL,
    decision_at=NULL,decision_by=NULL WHERE email='client101@fixture.test';
DELETE FROM driving_licenses WHERE user_id=(SELECT id FROM users WHERE email='client101@fixture.test');
UPDATE users SET verification_status='blocked',decision_reason='Учебная блокировка'
WHERE email='client100@fixture.test';
UPDATE driving_licenses SET expiration_date='2025-01-31'
WHERE user_id=(SELECT id FROM users WHERE email='client99@fixture.test');
INSERT INTO services(name,price) VALUES ('Бустер',50);
INSERT INTO promocodes(code,percent,valid_from,valid_until)
VALUES ('FREE100',100,'2024-01-01','2034-01-01');

-- История поездок и обслуживания. Время определяется часами симуляции.
SELECT setseed(:fixture_seed::double precision / 2147483647);
SELECT set_config('carsharing.fixture_count', :'trip_count', true);
CREATE TEMP TABLE fleet_events (
    slot integer, vehicle_id bigint PRIMARY KEY, due timestamptz NOT NULL,
    kind text NOT NULL, rental_id bigint, planned_km integer
) ON COMMIT DROP;

DO $$
DECLARE
    e fleet_events%ROWTYPE;
    queue fleet_events[] := ARRAY[]::fleet_events[];
    car vehicles%ROWTYPE;
    fleet vehicles[] := ARRAY[]::vehicles[];
    chosen tariffs%ROWTYPE;
    trip rentals%ROWTYPE;
    drivers bigint[]; admin_id bigint; driver bigint; candidate integer;
    seat services%ROWTYPE; booster services%ROWTYPE; selected bigint[]; promo promocodes%ROWTYPE;
    retry_driver bigint; retry_at timestamptz;
    began integer := 0; finished integer := 0;
    target integer := current_setting('carsharing.fixture_count')::integer;
    km integer; speed integer; minutes integer; remaining integer; refilled integer;
    mode tariff_mode; charge numeric; key uuid; next_time timestamptz;
BEGIN
    SELECT array_agg(id ORDER BY email) INTO drivers FROM users WHERE role='client' AND verification_status='verified' AND email<>'client99@fixture.test';
    SELECT id INTO STRICT admin_id FROM users WHERE role='admin';
    SELECT * INTO STRICT seat FROM services WHERE name='Детское кресло';
    SELECT * INTO STRICT booster FROM services WHERE name='Бустер';
    FOR car IN SELECT * FROM vehicles ORDER BY vin LOOP
        -- В первой поездке DEMO1 остаток топлива снизится с 16% до 14%, и машина попадёт на заправку.
        IF car.license_plate_number='DEMO1' THEN
            remaining := 16;
            next_time := timestamptz '2025-01-31 09:00+03';
        ELSIF car.license_plate_number='DEMO2' THEN
            remaining := 17;
            next_time := timestamptz '2025-01-31 09:01+03';
        ELSE
            remaining := 25+floor(random()*71)::integer;
            next_time := timestamptz '2025-01-31 09:02+03'+floor(random()*180)*interval '1 minute';
        END IF;
        car.fuel_level := remaining;
        fleet := array_append(fleet,car);
        e.slot := cardinality(queue)+1;
        e.vehicle_id := car.id;
        e.due := next_time;
        e.kind := 'start';
        queue := array_append(queue,e);
    END LOOP;

    WHILE finished < target LOOP
        SELECT * INTO STRICT e FROM unnest(queue) AS pending ORDER BY due,vehicle_id LIMIT 1;
        car := fleet[e.slot];
        next_time := e.due; -- Сохраняем время текущего события до назначения следующего.
        CASE e.kind
        WHEN 'start' THEN
            began := began+1;
            candidate := 1+floor(random()*cardinality(drivers))::integer;
            -- Клиентов больше, чем машин. Начиная со случайной позиции в списке, ищем первого свободного водителя.
            LOOP
                driver := drivers[candidate];
                EXIT WHEN (driver IS DISTINCT FROM retry_driver OR e.due>=retry_at) AND NOT EXISTS (SELECT FROM rentals WHERE user_id=driver AND status='active');
                candidate := 1+candidate%cardinality(drivers);
            END LOOP;
            mode := CASE WHEN began IN (1,3) THEN 'km' WHEN began=2 THEN 'minute'
                         WHEN random()<0.5 THEN 'minute' ELSE 'km' END;
            SELECT * INTO STRICT chosen FROM tariffs WHERE billing_mode=mode AND enabled;
            IF began IN (1,2) THEN
                km := 10; speed := 30;
            ELSIF began=3 THEN
                km := 0; speed := 30;
            ELSE
                km := 3+floor(random()*33)::integer;
                speed := 20+floor(random()*26)::integer;
            END IF;
            minutes := greatest(1,ceil(60.0*km/speed)::integer);
            selected := ARRAY[]::bigint[];
            IF began IN (1,4) OR (began>4 AND random()<0.10) THEN
                selected := array_append(selected,seat.id);
            END IF;
            IF began=1 OR (began>4 AND random()<0.04) THEN
                selected := array_append(selected,booster.id);
            END IF;
            promo := NULL;
            IF began IN (1,4) THEN
                SELECT * INTO STRICT promo FROM promocodes WHERE code=CASE WHEN began=1 THEN 'FIRST10' ELSE 'FREE100' END;
            END IF;
            INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,status,start_km,start_fuel,
                billing_mode,unit_rate,discount_pct,start_key,start_payload)
            VALUES(driver,car.id,chosen.id,e.due,'active',car.kilometrage,car.fuel_level,
                chosen.billing_mode,chosen.unit_rate,coalesce(promo.percent,0),md5('real-start-'||began)::uuid,
                jsonb_build_object('vehicle_id',car.id,'tariff_id',chosen.id,'service_ids',to_jsonb(selected),'promo_code',promo.code))
            RETURNING * INTO trip;
            INSERT INTO rental_services(rental_id,service_id,unit_price)
            SELECT trip.id,s.id,s.price FROM services s WHERE s.id=ANY(selected);
            IF promo.id IS NOT NULL THEN
                INSERT INTO user_promocodes VALUES(driver,promo.id,e.due-interval '1 day',trip.id,e.due);
            END IF;
            car.status := 'rented';
            e.kind := 'finish';
            e.due := e.due+minutes*interval '1 minute';
            e.rental_id := trip.id;
            e.planned_km := km;
        WHEN 'finish' THEN
            SELECT * INTO STRICT trip FROM rentals WHERE id=e.rental_id;
            -- Бак вмещает 50 л, расход — 8 л на 100 км. Уровень топлива измеряется в целых процентах.
            remaining := trip.start_fuel-CASE WHEN e.planned_km=0 THEN 0 ELSE greatest(1,round(e.planned_km*0.16)::integer) END;
            minutes := ceil(extract(epoch FROM e.due-trip.start_time)/60)::integer;
            charge := trip.unit_rate*(CASE WHEN trip.billing_mode='km' THEN e.planned_km ELSE minutes END);
            charge := round(charge*(1-trip.discount_pct/100) +
                (SELECT coalesce(sum(unit_price),0) FROM rental_services WHERE rental_id=trip.id),2);
            key := md5('real-finish-'||trip.start_key)::uuid;
            UPDATE rentals SET status='completed',end_time=e.due,end_km=start_km+e.planned_km,
                distance_km=e.planned_km,end_fuel=remaining,price=charge,finish_key=key,
                finish_payload=jsonb_build_object('end_km',trip.start_km+e.planned_km,'end_fuel',remaining)
            WHERE id=trip.id;
            INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
            VALUES(trip.id,charge,CASE WHEN charge>0 AND (trip.start_key=md5('real-start-1')::uuid OR finished=target-1) THEN 'failed'
                                       ELSE 'succeeded' END,e.due,key);
            IF trip.start_key=md5('real-start-1')::uuid THEN
                retry_driver := trip.user_id;
                retry_at := e.due+interval '1 minute';
                INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
                VALUES(trip.id,charge,'succeeded',retry_at,md5('retry-'||trip.start_key)::uuid);
            END IF;
            car.kilometrage := trip.start_km+e.planned_km;
            car.fuel_level := remaining;
            car.status := CASE WHEN remaining<15 THEN 'maintenance' ELSE 'available' END;
            IF remaining<15 THEN
                INSERT INTO maintenance(vehicle_id,origin,source_rental_id,reason,opened_at)
                VALUES(car.id,'auto_low_fuel',trip.id,'low_fuel',e.due);
                e.kind := 'refuel';
                e.due := e.due+(20+floor(random()*41))*interval '1 minute';
            ELSE
                e.kind := 'start';
                e.due := e.due+(10+floor(random()*81))*interval '1 minute';
            END IF;
            finished := finished+1;
        WHEN 'refuel' THEN
            refilled := 90+floor(random()*11)::integer;
            UPDATE maintenance SET closed_at=e.due,closed_by=admin_id,close_km=car.kilometrage,
                close_fuel=refilled,close_key=md5('real-close-'||e.rental_id)::uuid
            WHERE source_rental_id=e.rental_id AND closed_at IS NULL;
            car.fuel_level := refilled;
            car.status := 'available';
            e.kind := 'start';
            e.due := e.due+(10+floor(random()*81))*interval '1 minute';
        END CASE;
        queue[e.slot] := e;
        fleet[e.slot] := car;
    END LOOP;
    -- Записываем итоговое состояние парка. История переходов уже сохранена в арендах и записях о ТО.
    UPDATE vehicles v SET kilometrage=f.kilometrage, fuel_level=f.fuel_level,status=f.status
    FROM unnest(fleet) f WHERE v.id=f.id;
    -- В конце добавляем в парк машину с низким остатком топлива и открываем заявку на заправку.
    WITH intake AS (
        INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,
            fuel_level,kilometrage,status,commissioned_at)
        SELECT min(id),'SHOP01','TEST0000000000001',2022,'petrol',14,1000,'maintenance',next_time
        FROM models RETURNING id
    )
    INSERT INTO maintenance(vehicle_id,origin,reason,opened_at)
    SELECT id,'auto_low_fuel','low_fuel',next_time FROM intake;
END $$;
REFRESH MATERIALIZED VIEW mv_monthly_revenue;
