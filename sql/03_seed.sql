-- psql variables: trip_count, fixture_seed. Load into an empty migrated database.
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

-- Standalone use defaults to the original demo history.
\if :{?catalog_only}
\else
\set catalog_only false
\endif
\if :catalog_only
-- The realistic profile supplies its own chronological history after this script.
\else
-- Dense fixture ordinals are independent of identity sequence gaps after rolled-back imports.
CREATE TEMP TABLE fixture_users ON COMMIT DROP AS
SELECT id, row_number() OVER (ORDER BY email) AS slot FROM users WHERE role='client';
CREATE TEMP TABLE fixture_cars ON COMMIT DROP AS
SELECT id, row_number() OVER (ORDER BY vin) AS slot FROM vehicles;
CREATE TEMP TABLE trips ON COMMIT DROP AS
WITH schedule AS (
    SELECT g, c.id AS car,u.id AS driver,t.id AS tariff,t.billing_mode,t.unit_rate,
           (3+mod(g::bigint*17+:fixture_seed,19))::int AS km,
           (1+mod(g::bigint*7+:fixture_seed,22))::int AS minutes,
           timestamptz '2025-01-01 09:00+03'+g*(CASE WHEN :trip_count <= 10000 THEN interval '2 hours' ELSE interval '3 minutes' END) AS started
    FROM generate_series(1,:trip_count) g
    JOIN fixture_cars c ON c.slot=1+(g-1)%32
    JOIN fixture_users u ON u.slot=1+(g-1)%100
    JOIN tariffs t ON t.billing_mode=CASE WHEN g%2=0 THEN 'minute' ELSE 'km' END
)
SELECT s.*, (sum(km) OVER (PARTITION BY car ORDER BY g)-km)::integer AS km_before,
       started+minutes*interval '1 minute' AS finished,
       round(unit_rate*(CASE WHEN billing_mode='minute' THEN minutes ELSE km END)
            *(CASE WHEN g=1 THEN 0.9 ELSE 1 END)+(CASE WHEN g%10=0 THEN 80 ELSE 0 END),2) AS total
FROM schedule s;

INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,end_time,status,start_km,end_km,distance_km,
    start_fuel,end_fuel,billing_mode,unit_rate,discount_pct,price,start_key,finish_key,start_payload,finish_payload)
SELECT driver,car,tariff,started,finished,'completed',km_before,km_before+km,km,70,70,
       billing_mode,unit_rate,CASE WHEN g=1 THEN 10 ELSE 0 END,total,
       md5('start'||g)::uuid,md5('finish'||g)::uuid,
       jsonb_build_object('vehicle_id',car,'tariff_id',tariff,'service_ids',
          CASE WHEN g%10=0 THEN jsonb_build_array((SELECT id FROM services WHERE price=80)) ELSE '[]'::jsonb END,
          'promo_code',CASE WHEN g=1 THEN 'FIRST10' END),
       jsonb_build_object('end_km',km_before+km,'end_fuel',70)
FROM trips;
INSERT INTO rental_services
SELECT r.id,s.id,s.price FROM trips t JOIN rentals r ON r.start_key=md5('start'||t.g)::uuid
CROSS JOIN services s WHERE t.g%10=0 AND s.price=80;
INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
SELECT r.id,r.price,CASE WHEN t.g>=:trip_count-1 THEN 'failed' ELSE 'succeeded' END,r.end_time,r.finish_key
FROM trips t JOIN rentals r ON r.start_key=md5('start'||t.g)::uuid;
INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
SELECT r.id,r.price,'succeeded',r.end_time+interval '1 minute',md5('retry'||t.g)::uuid
FROM trips t JOIN rentals r ON r.start_key=md5('start'||t.g)::uuid WHERE t.g=:trip_count-1;
INSERT INTO user_promocodes
SELECT r.user_id,p.id,r.start_time-interval '1 day',r.id,r.start_time
FROM rentals r CROSS JOIN promocodes p WHERE r.discount_pct>0;
UPDATE vehicles v SET kilometrage=h.km
FROM (SELECT car,max(km_before+km) AS km FROM trips GROUP BY car) h WHERE h.car=v.id;

-- An active trip, one low-fuel vehicle in service, and an unused service.
WITH v AS (SELECT * FROM vehicles ORDER BY vin LIMIT 1),
u AS (SELECT id FROM fixture_users WHERE slot=1+(:trip_count%100)),
t AS (SELECT * FROM tariffs WHERE billing_mode='minute')
INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,status,start_km,start_fuel,billing_mode,unit_rate,start_key,start_payload)
SELECT u.id,v.id,t.id,(SELECT max(finished) FROM trips)+interval '1 hour','active',
v.kilometrage,v.fuel_level,t.billing_mode,t.unit_rate,md5('active')::uuid,
jsonb_build_object('vehicle_id',v.id,'tariff_id',t.id,'service_ids','[]'::jsonb,'promo_code',NULL)
FROM u,v,t;
UPDATE vehicles SET status='rented' WHERE id=(SELECT vehicle_id FROM rentals WHERE status='active');
WITH v AS (
    INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,fuel_level,kilometrage,status,commissioned_at)
    SELECT min(id),'SHOP01','TEST0000000000001',2022,'petrol',14,1000,'maintenance','2025-01-01' FROM models RETURNING *
)
INSERT INTO maintenance(vehicle_id,origin,reason,opened_at) SELECT id,'auto_low_fuel','low_fuel',commissioned_at FROM v;
REFRESH MATERIALIZED VIEW mv_monthly_revenue;

\endif
