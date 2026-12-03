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
        generate(1000, 42, "realistic")

        def scalar(sql):
            return run(sql, tuples=True).strip()

        assert scalar("SELECT count(*) FROM rentals WHERE status='completed';") == "1000"
        assert scalar("""
            SELECT count(*) FROM rentals r LEFT JOIN maintenance m ON m.source_rental_id=r.id
            WHERE r.status='completed' AND (
                (r.end_fuel<15) <> (m.id IS NOT NULL)
                OR m.opened_at<>r.end_time OR m.vehicle_id<>r.vehicle_id
                OR r.end_fuel <> r.start_fuel-greatest(1,round(r.distance_km*0.16))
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
            SELECT r.start_fuel,r.distance_km,r.end_fuel,extract(epoch FROM r.end_time-r.start_time)::integer/60,
                   m.close_km, m.close_fuel>=90
            FROM rentals r JOIN vehicles v ON v.id=r.vehicle_id
            LEFT JOIN maintenance m ON m.source_rental_id=r.id WHERE v.license_plate_number='DEMO1'
            ORDER BY r.start_time LIMIT 1;
        """) == "16|10|14|20|10|t"
    finally:
        run(f"DROP SCHEMA {schema} CASCADE;")
