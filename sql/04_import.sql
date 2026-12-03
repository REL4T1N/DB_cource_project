-- Команда COPY получает строки локального CSV в кодировке UTF-8 через стандартный ввод psql.
SELECT pg_advisory_xact_lock(7812510601);
CREATE TEMP TABLE vehicle_csv (
    line_no bigint GENERATED ALWAYS AS IDENTITY, model_id text, plate text, vin text, manufacture_year text,
    fuel_type text, fuel_level text, kilometrage text, commissioned_at text
) ON COMMIT DROP;
-- Загрузка строк CSV
DO $$
DECLARE row_data vehicle_csv; model_key bigint; new_id bigint; fuel smallint; entered timestamptz;
BEGIN
    FOR row_data IN SELECT * FROM vehicle_csv ORDER BY line_no LOOP
        BEGIN
            model_key := row_data.model_id::bigint;
            fuel := row_data.fuel_level::smallint;
            entered := row_data.commissioned_at::timestamptz;
            IF row_data.manufacture_year::int NOT BETWEEN 1886 AND extract(year FROM entered)
                OR btrim(row_data.fuel_type)='' THEN RAISE EXCEPTION 'invalid manufacture year or fuel type'; END IF;
            INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,
                fuel_level,kilometrage,status,commissioned_at)
            VALUES(model_key,upper(btrim(row_data.plate)),upper(btrim(row_data.vin)),row_data.manufacture_year::smallint,
                btrim(row_data.fuel_type),fuel,row_data.kilometrage::int,
                CASE WHEN fuel<15 THEN 'maintenance' ELSE 'available' END,entered)
            RETURNING id INTO new_id;
            IF fuel<15 THEN
                INSERT INTO maintenance(vehicle_id,origin,reason,opened_at)
                VALUES(new_id,'auto_low_fuel','low_fuel',entered);
            END IF;
        EXCEPTION WHEN OTHERS THEN
            RAISE EXCEPTION 'CSV record % (header is record 1): %',row_data.line_no+1,SQLERRM;
        END;
    END LOOP;
END $$;
