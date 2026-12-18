from uuid import uuid4

from db import run
from generate_data import generate
from migrate import migrate


def test_realistic_fleet_history(monkeypatch):
    schema = "realistic_test_" + uuid4().hex
    run(f"CREATE SCHEMA {schema};")
    try:
        monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema}")
        migrate()
        generate(1000, 42, "demo")

        def scalar(sql):
            return run(sql, tuples=True).strip()

        assert scalar("SELECT count(*) FROM rentals WHERE status='completed';") == "1000"
        assert scalar("""
            SELECT count(*) FROM rentals r LEFT JOIN maintenance m ON m.source_rental_id=r.id
            WHERE r.status='completed' AND (
                (r.end_fuel<15) <> (m.id IS NOT NULL)
                OR m.opened_at<>r.end_time OR m.vehicle_id<>r.vehicle_id
                OR r.end_fuel <> r.start_fuel-CASE WHEN (r.end_km - r.start_km)=0 THEN 0 ELSE greatest(1,round((r.end_km - r.start_km)*0.16)) END
                OR (m.closed_at IS NOT NULL AND
                    (m.close_km<>r.end_km OR m.close_fuel NOT BETWEEN 90 AND 100)));
        """) == "0"
        assert scalar("""
            WITH history AS (
                SELECT r.*, lead(start_time) OVER w AS next_start,lead(start_km) OVER w AS next_km,
                    lead(start_fuel) OVER w AS next_fuel
                FROM rentals r WINDOW w AS (PARTITION BY vehicle_id ORDER BY start_time)
            )
            SELECT count(*) FROM history h LEFT JOIN maintenance m ON m.source_rental_id=h.id
            WHERE next_start IS NOT NULL AND (end_time IS NULL OR next_start<end_time OR next_km<>end_km
                OR next_fuel<>coalesce(m.close_fuel,end_fuel)
                OR (m.id IS NOT NULL AND (m.closed_at IS NULL OR next_start<m.closed_at)));
        """) == "0"
        assert scalar("""
            SELECT count(*) FROM vehicles v WHERE
                (status='rented') <> EXISTS(SELECT FROM rentals r WHERE r.vehicle_id=v.id AND r.status='active')
                OR (status='maintenance') <> EXISTS(SELECT FROM maintenance m WHERE m.vehicle_id=v.id AND m.closed_at IS NULL);
        """) == "0"
        assert scalar("""
            SELECT r.start_fuel,(r.end_km - r.start_km),r.end_fuel,extract(epoch FROM r.end_time-r.start_time)::integer/60,
                   m.close_km, m.close_fuel>=90
            FROM rentals r JOIN vehicles v ON v.id=r.vehicle_id
            LEFT JOIN maintenance m ON m.source_rental_id=r.id WHERE v.license_plate_number='DEMO1'
            ORDER BY r.start_time LIMIT 1;
        """) == "16|10|14|20|10|t"
        # Обязательные сценарии представлены связанными записями при любом распределении машин по статусам.
        assert scalar("""
            SELECT count(*) FILTER (WHERE p.status='failed'),
                   count(DISTINCT r.id) FILTER (WHERE p.status='failed' AND EXISTS (
                       SELECT FROM payments paid WHERE paid.rental_id=r.id AND paid.status='succeeded'))
            FROM payments p JOIN rentals r ON r.id=p.rental_id;
        """) == "2|1"
        assert scalar("""
            SELECT count(*) FROM rentals r WHERE status='completed' AND price>0 AND NOT EXISTS
                (SELECT FROM payments WHERE rental_id=r.id AND status='succeeded');
        """) == "1"
        assert scalar("""
            SELECT count(*) FROM rentals r WHERE status='completed' AND price<>round(
                (CASE WHEN billing_mode='km' THEN (end_km - start_km) ELSE
                  greatest(1,ceil(extract(epoch FROM end_time-start_time)/60)) END)
                *unit_rate*(1-discount_pct/100) +
                (SELECT coalesce(sum(unit_price),0) FROM rental_services WHERE rental_id=r.id),2);
        """) == "0"
        assert scalar("""
            SELECT EXISTS(SELECT FROM rentals WHERE (end_km - start_km)=0 AND billing_mode='km' AND price=0),
                   EXISTS(SELECT FROM rentals WHERE end_fuel=15),
                   EXISTS(SELECT FROM users u WHERE verification_status='verified' AND NOT EXISTS
                       (SELECT FROM rentals WHERE user_id=u.id)),
                   EXISTS(SELECT FROM services s WHERE NOT EXISTS (SELECT FROM rental_services WHERE service_id=s.id)),
                   (SELECT count(*) FROM user_promocodes WHERE used_at IS NOT NULL),
                   EXISTS(SELECT FROM maintenance WHERE closed_at IS NULL);
        """) == "t|t|t|t|2|t"
    finally:
        run(f"DROP SCHEMA {schema} CASCADE;")
