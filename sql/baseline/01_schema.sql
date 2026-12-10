-- Final schema 55, without historical intermediate definitions.
CREATE DOMAIN money_rub AS numeric(14,2) CHECK (VALUE >= 0 AND VALUE <> 'NaN');
CREATE DOMAIN fuel_percent AS smallint CHECK (VALUE BETWEEN 0 AND 100);
CREATE DOMAIN tariff_mode AS text CHECK (VALUE IN ('minute','km'));

CREATE TABLE users (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    full_name text NOT NULL CHECK (btrim(full_name) <> ''),
    phone text NOT NULL UNIQUE CHECK (phone ~ '^\+[1-9][0-9]{7,14}$'),
    email text NOT NULL UNIQUE CHECK (email = lower(btrim(email)) AND position('@' in email)>1),
    birth_date date NOT NULL,
    password_hash text NOT NULL,
    role text NOT NULL DEFAULT 'client' CHECK (role IN ('client','admin')),
    verification_status text DEFAULT 'pending',
    review_version integer NOT NULL DEFAULT 0 CHECK (review_version >= 0),
    review_submitted_at timestamptz, decision_by bigint REFERENCES users ON DELETE RESTRICT ON UPDATE RESTRICT,
    decision_at timestamptz, decision_reason text,
    rating numeric(2,1) CHECK (rating BETWEEN 0 AND 5),
    -- Допуск нужен клиенту. У администратора это поле всегда NULL.
    CHECK ((role='admin' AND verification_status IS NULL) OR
           (role='client' AND verification_status IS NOT NULL AND
            verification_status IN ('pending','verified','rejected','blocked')))
);
CREATE TABLE driving_licenses (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL UNIQUE REFERENCES users ON DELETE RESTRICT ON UPDATE RESTRICT,
    driving_license_id text NOT NULL UNIQUE,
    issue_date date NOT NULL, expiration_date date NOT NULL CHECK (expiration_date > issue_date)
);
CREATE TABLE license_categories (
    license_id bigint NOT NULL REFERENCES driving_licenses ON DELETE CASCADE ON UPDATE RESTRICT,
    category text NOT NULL CHECK (category ~ '^[A-Z][A-Z0-9]*$'),
    -- У одних прав может быть несколько категорий. Каждую разрешено указать один раз.
    PRIMARY KEY (license_id, category)
);
CREATE TABLE brands (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL CHECK (length(btrim(name)) > 0)
);
CREATE TABLE models (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    brand_id bigint NOT NULL REFERENCES brands ON DELETE RESTRICT ON UPDATE RESTRICT,
    name text NOT NULL CHECK (length(btrim(name)) > 0),
    category text NOT NULL CHECK (category ~ '^[A-Z][A-Z0-9]*$')
);
CREATE TABLE tariffs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE, billing_mode tariff_mode NOT NULL,
    unit_rate money_rub NOT NULL CHECK (unit_rate > 0), enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE vehicles (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model_id bigint NOT NULL REFERENCES models ON DELETE RESTRICT ON UPDATE RESTRICT,
    license_plate_number text NOT NULL UNIQUE CHECK (license_plate_number=upper(btrim(license_plate_number)) AND license_plate_number<>''),
    vin text NOT NULL UNIQUE CHECK (vin ~ '^[A-HJ-NPR-Z0-9]{17}$'),
    manufacture_year smallint NOT NULL, fuel_type text NOT NULL,
    fuel_level fuel_percent NOT NULL, kilometrage integer NOT NULL CHECK (kilometrage>=0),
    status text NOT NULL CHECK (status IN ('available','rented','maintenance')),
    commissioned_at timestamptz NOT NULL,
    -- Для выдачи нужно хотя бы 15% топлива. При другом статусе эта проверка порога пропускается.
    CHECK (status <> 'available' OR fuel_level >= 15)
);
CREATE TABLE rentals (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users ON DELETE RESTRICT ON UPDATE RESTRICT, vehicle_id bigint NOT NULL REFERENCES vehicles ON DELETE RESTRICT ON UPDATE RESTRICT,
    tariff_id bigint NOT NULL REFERENCES tariffs ON DELETE RESTRICT ON UPDATE RESTRICT, start_time timestamptz NOT NULL, end_time timestamptz,
    status text NOT NULL CHECK (status IN ('active','completed')),
    start_km integer NOT NULL CHECK (start_km>=0), end_km integer, distance_km integer,
    start_fuel fuel_percent NOT NULL CHECK (start_fuel>=15), end_fuel fuel_percent,
    billing_mode tariff_mode NOT NULL, unit_rate money_rub NOT NULL CHECK (unit_rate>0),
    discount_pct numeric(5,2) NOT NULL DEFAULT 0 CHECK (discount_pct BETWEEN 0 AND 100),
    price money_rub, start_key uuid NOT NULL, finish_key uuid,
    start_payload jsonb NOT NULL, finish_payload jsonb,
    UNIQUE (user_id,start_key), UNIQUE (user_id,finish_key),
    -- На эти пары ссылаются промокоды и ТО: проверяются и поездка, и её владелец или машина.
    UNIQUE (id,user_id), UNIQUE (id,vehicle_id),
    -- Активная аренда: число заполненных полей возврата равно нулю — все семь ещё NULL.
    CHECK ((status='active' AND num_nonnulls(end_time,end_km,distance_km,end_fuel,price,finish_key,finish_payload)=0)
        -- Завершённая аренда: число NULL равно нулю — заполнены все семь полей возврата.
        OR (status='completed' AND num_nulls(end_time,end_km,distance_km,end_fuel,price,finish_key,finish_payload)=0
            -- Время и одометр не идут назад. Пробег 0 км допустим, если показания совпали.
            AND end_time>=start_time AND end_km>=start_km AND distance_km=end_km-start_km))
);
CREATE TABLE services (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL UNIQUE, price money_rub NOT NULL,
    enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE rental_services (
    rental_id bigint NOT NULL REFERENCES rentals ON DELETE RESTRICT ON UPDATE RESTRICT, service_id bigint NOT NULL REFERENCES services ON DELETE RESTRICT ON UPDATE RESTRICT,
    unit_price money_rub NOT NULL, PRIMARY KEY (rental_id, service_id)
);
CREATE TABLE payments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    rental_id bigint NOT NULL REFERENCES rentals ON DELETE RESTRICT ON UPDATE RESTRICT, amount money_rub NOT NULL,
    status text NOT NULL CHECK (status IN ('succeeded','failed')),
    attempted_at timestamptz NOT NULL, request_key uuid NOT NULL, UNIQUE (rental_id, request_key)
);
CREATE TABLE promocodes (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, code text NOT NULL UNIQUE CHECK (code=upper(btrim(code)) AND code<>''),
    percent numeric(5,2) NOT NULL CHECK (percent>0 AND percent<=100),
    valid_from timestamptz NOT NULL, valid_until timestamptz NOT NULL CHECK (valid_until>valid_from),
    enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE user_promocodes (
    user_id bigint NOT NULL REFERENCES users ON DELETE RESTRICT ON UPDATE RESTRICT, promocode_id bigint NOT NULL REFERENCES promocodes ON DELETE RESTRICT ON UPDATE RESTRICT,
    assigned_at timestamptz NOT NULL, rental_id bigint UNIQUE, used_at timestamptz,
    PRIMARY KEY(user_id,promocode_id),
    -- Код можно применить только к поездке того клиента, которому он выдан.
    FOREIGN KEY(rental_id,user_id) REFERENCES rentals(id,user_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    -- До применения оба поля пусты; после применения нужны и время, и ссылка на аренду.
    CHECK ((used_at IS NULL)=(rental_id IS NULL) AND used_at>=assigned_at)
);
CREATE TABLE maintenance (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, vehicle_id bigint NOT NULL REFERENCES vehicles ON DELETE RESTRICT ON UPDATE RESTRICT,
    opened_by bigint REFERENCES users ON DELETE RESTRICT ON UPDATE RESTRICT, closed_by bigint REFERENCES users ON DELETE RESTRICT ON UPDATE RESTRICT, source_rental_id bigint UNIQUE,
    origin text NOT NULL, reason text NOT NULL CHECK (btrim(reason)<>''),
    opened_at timestamptz NOT NULL, closed_at timestamptz, open_key uuid, close_key uuid,
    close_km integer CHECK (close_km>=0), close_fuel fuel_percent CHECK (close_fuel>=15),
    UNIQUE(opened_by,open_key), UNIQUE(closed_by,close_key),
    FOREIGN KEY(source_rental_id,vehicle_id) REFERENCES rentals(id,vehicle_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CHECK ((origin='manual' AND opened_by IS NOT NULL AND open_key IS NOT NULL AND source_rental_id IS NULL)
        OR (origin='auto_low_fuel' AND opened_by IS NULL AND open_key IS NULL AND reason='low_fuel')),
    -- Открытое ТО: заполнено 0 из 5 полей закрытия. Закрытое ТО: заполнены все 5.
    CHECK (num_nonnulls(closed_by,closed_at,close_key,close_km,close_fuel) IN (0,5) AND closed_at>=opened_at)
);

CREATE TABLE audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity text NOT NULL CHECK (entity IN ('rentals', 'vehicles', 'users')),
    entity_id bigint NOT NULL,
    action text NOT NULL CHECK (action IN ('INSERT', 'UPDATE', 'DELETE')),
    -- Без внешнего ключа: журнал сохраняется после удаления автора.
    actor_id bigint CHECK (actor_id > 0),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    old_row jsonb,
    new_row jsonb,
    CHECK ((action = 'INSERT' AND old_row IS NULL AND new_row IS NOT NULL)
        OR (action = 'UPDATE' AND old_row IS NOT NULL AND new_row IS NOT NULL)
        OR (action = 'DELETE' AND old_row IS NOT NULL AND new_row IS NULL))
);


CREATE TABLE payment_simulator_config (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    decline boolean NOT NULL DEFAULT false
);

CREATE TABLE schema_migrations (
    version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT current_timestamp
);
