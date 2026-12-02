INSERT INTO users(full_name,phone,email,birth_date,password_hash) VALUES
('Первый','+71111111111','one@test.local','1990-01-01','disabled'),
('Второй','+72222222222','two@test.local','1992-01-01','disabled');
INSERT INTO brands(name) VALUES ('Контроль');
INSERT INTO models(brand_id,name,category) VALUES(1,'Модель','B');
INSERT INTO tariffs(name,billing_mode,unit_rate) VALUES ('Минута','minute',10);
INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,fuel_level,kilometrage,status,commissioned_at)
VALUES(1,'CTRL','ABCDEFGH123456789',2020,'petrol',50,60,'available','2024-01-01');
INSERT INTO rentals(user_id,vehicle_id,tariff_id,start_time,end_time,status,start_km,end_km,distance_km,
 start_fuel,end_fuel,billing_mode,unit_rate,price,start_key,finish_key,start_payload,finish_payload)
SELECT 1,1,1,started,started+duration*interval '1 minute','completed',km,km+20,20,
 50,50,'minute',10,duration*10,md5('s'||km)::uuid,md5('f'||km)::uuid,'{}','{}'
FROM (VALUES ('2025-01-05 10:00+03'::timestamptz,30,0),('2025-01-20 10:00+03',20,20),
 ('2025-02-02 10:00+03',60,40)) data(started,duration,km);
INSERT INTO payments(rental_id,amount,status,attempted_at,request_key)
SELECT id,price,'succeeded',end_time,finish_key FROM rentals;
