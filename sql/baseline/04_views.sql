CREATE VIEW v_available_vehicles AS
SELECT v.id, b.name AS brand, m.name AS model, v.license_plate_number, v.fuel_level, t.tariffs
FROM vehicles v JOIN models m ON m.id=v.model_id JOIN brands b ON b.id=m.brand_id
-- Собираем все тарифы в один список: каждой машине соответствует одна строка каталога.
CROSS JOIN (SELECT jsonb_agg(jsonb_build_object('id',id,'name',name,'billing_mode',billing_mode,
    'unit_rate',unit_rate,'currency','RUB') ORDER BY id) AS tariffs FROM tariffs WHERE enabled) t
WHERE v.status='available' AND v.fuel_level>=15 AND t.tariffs IS NOT NULL
  AND NOT EXISTS (SELECT FROM maintenance x WHERE x.vehicle_id=v.id AND x.closed_at IS NULL)
  AND NOT EXISTS (SELECT FROM rentals r WHERE r.vehicle_id=v.id AND r.status='active');

-- Расстояние вычисляем из показаний одометра. До возврата результат равен NULL.
CREATE VIEW v_rental_details AS
SELECT r.id, r.user_id, r.vehicle_id, r.tariff_id, r.start_time, r.end_time,
       r.status, r.start_km, r.end_km, r.end_km - r.start_km AS distance_km,
       r.start_fuel, r.end_fuel, r.billing_mode, r.unit_rate, r.discount_pct,
       r.price, r.start_key, r.finish_key, r.start_payload, r.finish_payload,
       u.full_name, v.license_plate_number, coalesce(s.items,'[]'::jsonb) AS services,
       coalesce(p.paid,0) AS paid, coalesce(p.attempts,0) AS payment_attempts
FROM rentals r JOIN users u ON u.id=r.user_id JOIN vehicles v ON v.id=r.vehicle_id
-- Услуги и платежи собираем отдельно для текущей аренды: две услуги и две попытки оплаты не удвоят сумму.
LEFT JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object('id',s.id,'name',s.name,'price',rs.unit_price) ORDER BY s.id) AS items
    FROM rental_services rs JOIN services s ON s.id=rs.service_id WHERE rs.rental_id=r.id
) s ON true
LEFT JOIN LATERAL (
    SELECT sum(amount) FILTER (WHERE status='succeeded') AS paid, count(*) AS attempts
    FROM payments WHERE rental_id=r.id
) p ON true;

-- Месячные суммы хранятся до следующего REFRESH MATERIALIZED VIEW.
CREATE MATERIALIZED VIEW mv_monthly_revenue AS
SELECT date_trunc('month',attempted_at AT TIME ZONE 'Europe/Moscow')::date AS month, sum(amount) AS revenue
FROM payments WHERE status='succeeded' GROUP BY 1;
CREATE UNIQUE INDEX monthly_revenue_month ON mv_monthly_revenue(month); -- для конкурентного обновления и ускорения поиска по месяцам

CREATE VIEW lock_users AS
    SELECT id, role, birth_date, verification_status, true AS lock_only FROM users;
CREATE VIEW lock_driving_licenses AS
    SELECT id, user_id, issue_date, expiration_date, true AS lock_only FROM driving_licenses;
CREATE VIEW lock_license_categories AS
    SELECT license_id, category, true AS lock_only FROM license_categories;
CREATE VIEW lock_models AS
    SELECT id, category, true AS lock_only FROM models;
CREATE VIEW lock_tariffs AS
    SELECT id, enabled, billing_mode, unit_rate, true AS lock_only FROM tariffs;
CREATE VIEW lock_promocodes AS
    SELECT id, code, enabled, percent, valid_from, valid_until, true AS lock_only FROM promocodes;


CREATE VIEW v_available_vehicle_catalog AS
SELECT a.*, v.model_id, m.brand_id, v.fuel_type, v.kilometrage
FROM v_available_vehicles a JOIN vehicles v ON v.id=a.id JOIN models m ON m.id=v.model_id;
CREATE VIEW v_rental_cards AS
SELECT d.*, greatest(coalesce(d.price,0)-d.paid,0) AS debt,
       coalesce(p.items,'[]'::jsonb) AS payment_history
FROM v_rental_details d
LEFT JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object('id',p.id,'amount',p.amount,'status',p.status,
        'attempted_at',p.attempted_at) ORDER BY p.attempted_at,p.id) AS items
    FROM payments p WHERE p.rental_id=d.id
) p ON true;

CREATE VIEW v_maintenance_details AS
SELECT m.id,m.vehicle_id,m.source_rental_id,m.origin,m.reason,m.opened_by,m.closed_by,
       m.opened_at,m.closed_at,m.close_km,m.close_fuel,
       CASE WHEN m.closed_at IS NULL THEN 'open' ELSE 'closed' END AS state,
       v.license_plate_number,v.status AS vehicle_status,v.kilometrage,v.fuel_level
FROM maintenance m JOIN vehicles v ON v.id=m.vehicle_id;
