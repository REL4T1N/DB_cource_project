-- Run after catalog initialization, in the same transaction. Simulation clock, not wall time.
SELECT setseed(:fixture_seed::double precision / 2147483647);
SELECT set_config('carsharing.fixture_count', :'trip_count', true);
CREATE TEMP TABLE fleet_events (
    vehicle_id bigint PRIMARY KEY, due timestamptz NOT NULL,
    kind text NOT NULL, rental_id bigint, planned_km integer
) ON COMMIT DROP;

DO $$
DECLARE
    e fleet_events%ROWTYPE;
    car vehicles%ROWTYPE;
    chosen tariffs%ROWTYPE;
    trip rentals%ROWTYPE;
    drivers bigint[]; admin_id bigint; driver bigint; candidate integer;
    began integer := 0; finished integer := 0;
    target integer := current_setting('carsharing.fixture_count')::integer;
    km integer; speed integer; minutes integer; remaining integer; refilled integer;
    mode tariff_mode; charge numeric; key uuid; next_time timestamptz;
BEGIN
    SELECT array_agg(id ORDER BY email) INTO drivers FROM users WHERE role='client';
    SELECT id INTO STRICT admin_id FROM users WHERE role='admin';
    FOR car IN SELECT * FROM vehicles ORDER BY vin LOOP
        -- DEMO1 is a repeatable demonstration of the low-fuel boundary.
        IF car.license_plate_number='DEMO1' THEN
            remaining := 16;
            next_time := timestamptz '2025-01-01 09:00+03';
        ELSE
            remaining := 25+floor(random()*71)::integer;
            next_time := timestamptz '2025-01-01 09:01+03'+floor(random()*180)*interval '1 minute';
        END IF;
        UPDATE vehicles SET fuel_level=remaining WHERE id=car.id;
        INSERT INTO fleet_events(vehicle_id,due,kind) VALUES(car.id,next_time,'start');
    END LOOP;

    WHILE finished < target LOOP
        SELECT * INTO STRICT e FROM fleet_events ORDER BY due,vehicle_id LIMIT 1;
        SELECT * INTO STRICT car FROM vehicles WHERE id=e.vehicle_id;
        CASE e.kind
        WHEN 'start' THEN
            began := began+1;
            candidate := 1+floor(random()*cardinality(drivers))::integer;
            -- There are more clients than cars. Walk from a random offset to the first free driver.
            LOOP
                driver := drivers[candidate];
                EXIT WHEN NOT EXISTS (SELECT FROM rentals WHERE user_id=driver AND status='active');
                candidate := 1+candidate%cardinality(drivers);
            END LOOP;
            mode := CASE WHEN random()<0.5 THEN 'minute' ELSE 'km' END;
            SELECT * INTO STRICT chosen FROM tariffs WHERE billing_mode=mode AND enabled;
            IF began=1 THEN
                km := 10; speed := 30;
            ELSE
                km := 3+floor(random()*33)::integer;
                speed := 20+floor(random()*26)::integer;
            END IF;
            minutes := ceil(60.0*km/speed)::integer;
            INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,status,start_km,start_fuel,
                billing_mode,unit_rate,start_key,start_payload)
            VALUES(driver,car.id,chosen.id,e.due,'active',car.kilometrage,car.fuel_level,
                chosen.billing_mode,chosen.unit_rate,md5('real-start-'||began)::uuid,
                jsonb_build_object('vehicle_id',car.id,'tariff_id',chosen.id,'service_ids','[]'::jsonb,'promo_code',NULL))
            RETURNING * INTO trip;
            UPDATE vehicles SET status='rented' WHERE id=car.id;
            UPDATE fleet_events SET kind='finish',due=e.due+minutes*interval '1 minute',
                rental_id=trip.id,planned_km=km WHERE vehicle_id=car.id;
        WHEN 'finish' THEN
            SELECT * INTO STRICT trip FROM rentals WHERE id=e.rental_id;
            -- 50 L tank, 8 L/100 km. Instrument readings are integer percentages.
            remaining := trip.start_fuel-greatest(1,round(e.planned_km*0.16)::integer);
            minutes := ceil(extract(epoch FROM e.due-trip.start_time)/60)::integer;
            charge := trip.unit_rate*(CASE WHEN trip.billing_mode='km' THEN e.planned_km ELSE minutes END);
            key := md5('real-finish-'||trip.start_key)::uuid;
            UPDATE rentals SET status='completed',end_time=e.due,end_km=start_km+e.planned_km,
                distance_km=e.planned_km,end_fuel=remaining,price=charge,finish_key=key,
                finish_payload=jsonb_build_object('end_km',trip.start_km+e.planned_km,'end_fuel',remaining)
            WHERE id=trip.id;
            INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
            VALUES(trip.id,charge,'succeeded',e.due,key);
            UPDATE vehicles SET kilometrage=trip.start_km+e.planned_km,fuel_level=remaining,
                status=CASE WHEN remaining<15 THEN 'maintenance' ELSE 'available' END WHERE id=car.id;
            IF remaining<15 THEN
                INSERT INTO maintenance(vehicle_id,origin,source_rental_id,reason,opened_at)
                VALUES(car.id,'auto_low_fuel',trip.id,'low_fuel',e.due);
                UPDATE fleet_events SET kind='refuel',due=e.due+(20+floor(random()*41))*interval '1 minute'
                WHERE vehicle_id=car.id;
            ELSE
                UPDATE fleet_events SET kind='start',due=e.due+(10+floor(random()*81))*interval '1 minute'
                WHERE vehicle_id=car.id;
            END IF;
            finished := finished+1;
        WHEN 'refuel' THEN
            refilled := 90+floor(random()*11)::integer;
            UPDATE maintenance SET closed_at=e.due,closed_by=admin_id,close_km=car.kilometrage,
                close_fuel=refilled,close_key=md5('real-close-'||e.rental_id)::uuid
            WHERE source_rental_id=e.rental_id AND closed_at IS NULL;
            UPDATE vehicles SET fuel_level=refilled,status='available' WHERE id=car.id;
            UPDATE fleet_events SET kind='start',due=e.due+(10+floor(random()*81))*interval '1 minute'
            WHERE vehicle_id=car.id;
        END CASE;
    END LOOP;
END $$;
REFRESH MATERIALIZED VIEW mv_monthly_revenue;
