-- Расстояние уже вычисляется в v_rental_details. Для возврата остаются шесть полей.
ALTER TABLE rentals
    DROP CONSTRAINT rentals_check,
    DROP COLUMN distance_km,
    ADD CONSTRAINT rentals_check CHECK (
        (status='active' AND num_nonnulls(end_time,end_km,end_fuel,price,finish_key,finish_payload)=0)
        OR (status='completed' AND num_nulls(end_time,end_km,end_fuel,price,finish_key,finish_payload)=0
            AND end_time>=start_time AND end_km>=start_km)
    );
