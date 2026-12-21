-- Отчёт: 1
-- Доступные автомобили и действующие тарифы. Одна строка на машину.
SELECT * FROM v_available_vehicles ORDER BY id;

-- Отчёт: 2
-- Число поездок по маркам за период. Показываем марки с заданным минимумом поездок.
SELECT b.id,b.name,count(*) AS trips
FROM rentals r JOIN vehicles v ON v.id=r.vehicle_id JOIN models m ON m.id=v.model_id
JOIN brands b ON b.id=m.brand_id
WHERE r.start_time>=:'from_ts' AND r.start_time<:'to_ts'
GROUP BY b.id HAVING count(*)>=:min_rentals ORDER BY trips DESC,b.id;

-- Отчёт: 3
-- Клиенты, которые ни разу не начинали аренду.
SELECT u.id,u.full_name FROM users u WHERE role='client'
AND NOT EXISTS (SELECT FROM rentals r WHERE r.user_id=u.id) ORDER BY u.id;

-- Отчёт: 4
-- Выручка по месяцам московского времени. Учитываем только успешные платежи.
SELECT date_trunc('month',attempted_at AT TIME ZONE 'Europe/Moscow')::date AS month,sum(amount) AS revenue
FROM payments WHERE status='succeeded' AND attempted_at>=:'from_ts' AND attempted_at<:'to_ts'
GROUP BY 1 ORDER BY 1;

-- Отчёт: 5
-- Число заказов каждой услуги за период, включая услуги без заказов.
SELECT s.id,s.name,count(r.id) AS orders FROM services s
LEFT JOIN rental_services rs ON rs.service_id=s.id
-- Фильтр в ON сохраняет услуги без заказов за период. Для них COUNT(r.id) даёт 0
LEFT JOIN rentals r ON r.id=rs.rental_id AND r.start_time>=:'from_ts' AND r.start_time<:'to_ts'
GROUP BY s.id ORDER BY orders DESC,s.id;

-- Отчёт: 6
-- До трёх автомобилей каждой марки с наибольшим числом поездок за период
WITH counts AS (
    SELECT m.brand_id,v.id,count(r.id) AS trips FROM vehicles v JOIN models m ON m.id=v.model_id
    LEFT JOIN rentals r ON r.vehicle_id=v.id AND r.start_time>=:'from_ts' AND r.start_time<:'to_ts'
    GROUP BY m.brand_id,v.id
), ranked AS (
    SELECT *,row_number() OVER (PARTITION BY brand_id ORDER BY trips DESC,id) AS position FROM counts
)
SELECT * FROM ranked WHERE position<=3 ORDER BY brand_id,position;

-- Отчёт: 7
-- Выручка по месяцам и её изменение в рублях и процентах к предыдущему месяцу.
WITH months AS (
    -- generate_series создаёт календарь, включая месяцы без оплат
    SELECT g::date AS month FROM generate_series(
        date_trunc('month',:'from_ts'::timestamptz AT TIME ZONE 'Europe/Moscow'),
        -- Правая граница исключена. Вычитаем микросекунду, чтобы не добавить лишний месяц.
        date_trunc('month',(:'to_ts'::timestamptz-interval '1 microsecond') AT TIME ZONE 'Europe/Moscow'),
        interval '1 month') g
), totals AS (
    SELECT date_trunc('month',attempted_at AT TIME ZONE 'Europe/Moscow')::date AS month,sum(amount) AS revenue
    FROM payments WHERE status='succeeded' AND attempted_at>=:'from_ts' AND attempted_at<:'to_ts' GROUP BY 1
), series AS (
    SELECT m.month,coalesce(t.revenue,0) AS revenue FROM months m LEFT JOIN totals t USING(month)
), differences AS (
    SELECT *,lag(revenue) OVER (ORDER BY month) AS previous FROM series
)
-- Если в прошлом месяце выручка была нулевой, NULLIF исключает деление на ноль.
SELECT month,revenue,revenue-previous AS change,round(100*(revenue-previous)/nullif(previous,0),2) AS change_pct
FROM differences ORDER BY month;

-- Отчёт: 8
-- Загрузка машин за период. Показываем часы наблюдения и аренды, долю занятости и место в рейтинге.
WITH windows AS (
    -- GREATEST выбирает более позднюю дату — ввод машины в парк или начало периода.
    SELECT id,greatest(commissioned_at,:'from_ts'::timestamptz) AS lo,
           -- LEAST выбирает более раннюю границу — текущий момент или конец периода.
           least(current_timestamp,:'to_ts'::timestamptz) AS hi FROM vehicles
), hours AS (
    -- extract(epoch FROM …) переводит длительность интервала в секунды
    SELECT w.id,extract(epoch FROM w.hi-w.lo) AS observed_seconds,
           -- Обрезаем поездку по границам окна. Для активной поездки вместо NULL берём hi
           coalesce(sum(extract(epoch FROM least(coalesce(r.end_time,w.hi),w.hi)-greatest(r.start_time,w.lo)))
               -- FILTER исключает пустую строку LEFT JOIN. Без поездок COALESCE вернёт 0 секунд
               FILTER (WHERE r.id IS NOT NULL),0) AS occupied_seconds
    -- Берём только поездки, у которых есть пересечение с окном наблюдения
    FROM windows w LEFT JOIN rentals r ON r.vehicle_id=w.id AND r.start_time<w.hi AND (r.end_time IS NULL OR r.end_time>w.lo)
    WHERE w.lo<w.hi GROUP BY w.id,w.lo,w.hi
), ratios AS (
    SELECT *,100*occupied_seconds/observed_seconds AS pct FROM hours
)
SELECT id,round(observed_seconds/3600,2) AS observed_hours,round(occupied_seconds/3600,2) AS occupied_hours,
       round(pct,2) AS utilization_pct,dense_rank() OVER (ORDER BY pct DESC) AS position
FROM ratios ORDER BY position,id;

-- Отчёт: 9
-- Клиенты с долгом и сумма задолженности по всем завершённым поездкам.
WITH paid AS (
    -- Группируем платежи по аренде до JOIN, чтобы не учитывать цену поездки несколько раз
    SELECT rental_id,sum(amount) AS amount FROM payments WHERE status='succeeded' GROUP BY rental_id
)
SELECT u.id,u.full_name,sum(r.price-coalesce(p.amount,0)) AS debt
FROM rentals r JOIN users u ON u.id=r.user_id LEFT JOIN paid p ON p.rental_id=r.id
WHERE r.status='completed' GROUP BY u.id HAVING sum(r.price-coalesce(p.amount,0))>0 ORDER BY debt DESC,u.id;
