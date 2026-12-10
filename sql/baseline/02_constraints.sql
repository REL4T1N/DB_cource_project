CREATE UNIQUE INDEX brands_name_normalized ON brands(lower(btrim(name)));
CREATE UNIQUE INDEX models_name_normalized ON models(brand_id,lower(btrim(name)));
-- В индекс входят только активные аренды: машина и клиент могут встречаться в истории много раз.
CREATE UNIQUE INDEX one_active_vehicle ON rentals(vehicle_id) WHERE status='active';
CREATE UNIQUE INDEX one_active_client ON rentals(user_id) WHERE status='active';
-- Отказы и повторы сохраняются. Успешная оплата у каждой аренды может быть только одна.
CREATE UNIQUE INDEX one_successful_payment ON payments(rental_id) WHERE status='succeeded';
-- После закрытия заявки для той же машины можно открыть следующую.
CREATE UNIQUE INDEX one_open_maintenance ON maintenance(vehicle_id) WHERE closed_at IS NULL;

ALTER TABLE users ADD CONSTRAINT orm_cutover_55 CHECK (id IS NOT NULL);
-- Independent of ledger rows; removal of a completed stage is corruption.
ALTER TABLE users ADD CONSTRAINT baseline_v1_installed CHECK (id IS NOT NULL);
