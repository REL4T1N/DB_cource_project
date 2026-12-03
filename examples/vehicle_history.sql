-- В DBeaver подключитесь к carsharing_realistic и выполните запрос целиком.
WITH car AS (SELECT id FROM vehicles WHERE license_plate_number='DEMO1'),
events AS (
    SELECT r.start_time AS at, 4 AS seq, 'Начало аренды' AS event, r.id AS rental_id,
           r.start_km AS odometer_km, r.start_fuel AS fuel_pct, 'rented' AS state
    FROM rentals r JOIN car ON car.id=r.vehicle_id
    UNION ALL
    SELECT r.end_time,1,'Возврат',r.id,r.end_km,r.end_fuel,
           CASE WHEN r.end_fuel<15 THEN 'maintenance' ELSE 'available' END
    FROM rentals r JOIN car ON car.id=r.vehicle_id WHERE r.end_time IS NOT NULL
    UNION ALL
    SELECT m.opened_at,2,'Открыто ТО: заправка',r.id,r.end_km,r.end_fuel,'maintenance'
    FROM maintenance m JOIN car ON car.id=m.vehicle_id JOIN rentals r ON r.id=m.source_rental_id
    UNION ALL
    SELECT m.closed_at,3,'Заправка завершена',m.source_rental_id,m.close_km,m.close_fuel,'available'
    FROM maintenance m JOIN car ON car.id=m.vehicle_id WHERE m.closed_at IS NOT NULL
)
SELECT at AT TIME ZONE 'Europe/Moscow' AS moscow_time,event,rental_id,odometer_km,fuel_pct,state
FROM events ORDER BY at,seq,rental_id;
