-- psql -v after_id=0 -v from_ts=... -v to_ts=... -v client_id=...
-- Также задать -v trip_from=... -v trip_to=... для окна истории.
-- Одинаковые параметры для BEFORE/AFTER. Полуоткрытое окно [from_ts,to_ts).
EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM v_available_vehicles WHERE id > :after_id ORDER BY id LIMIT 50;

EXPLAIN (ANALYZE, BUFFERS)
SELECT count(*), coalesce(sum(amount),0)
FROM payments WHERE status='succeeded'
    AND attempted_at >= :'from_ts'::timestamptz AND attempted_at < :'to_ts'::timestamptz;

EXPLAIN (ANALYZE, BUFFERS)
SELECT r.* FROM rentals r WHERE user_id=:client_id
    AND start_time >= :'trip_from'::timestamptz AND start_time < :'trip_to'::timestamptz
ORDER BY start_time DESC, id DESC LIMIT 50;
