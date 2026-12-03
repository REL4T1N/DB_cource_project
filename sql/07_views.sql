CREATE VIEW v_available_vehicles AS
SELECT v.id, b.name AS brand, m.name AS model, v.license_plate_number, v.fuel_level, t.tariffs
FROM vehicles v JOIN models m ON m.id=v.model_id JOIN brands b ON b.id=m.brand_id
-- Собираем все тарифы в один список: каждой машине соответствует одна строка каталога.
CROSS JOIN (SELECT jsonb_agg(jsonb_build_object('id',id,'name',name,'billing_mode',billing_mode,
    'unit_rate',unit_rate,'currency','RUB') ORDER BY id) AS tariffs FROM tariffs WHERE enabled) t
WHERE v.status='available' AND v.fuel_level>=15 AND t.tariffs IS NOT NULL
  AND NOT EXISTS (SELECT FROM maintenance x WHERE x.vehicle_id=v.id AND x.closed_at IS NULL)
  AND NOT EXISTS (SELECT FROM rentals r WHERE r.vehicle_id=v.id AND r.status='active');

CREATE VIEW v_rental_details AS
SELECT r.*, u.full_name, v.license_plate_number, coalesce(s.items,'[]'::jsonb) AS services,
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
CREATE UNIQUE INDEX monthly_revenue_month ON mv_monthly_revenue(month);
