CREATE UNIQUE INDEX brands_name_normalized ON brands(lower(btrim(name)));
CREATE UNIQUE INDEX models_name_normalized ON models(brand_id,lower(btrim(name)));
CREATE UNIQUE INDEX one_active_vehicle ON rentals(vehicle_id) WHERE status='active';
CREATE UNIQUE INDEX one_active_client ON rentals(user_id) WHERE status='active';
CREATE UNIQUE INDEX one_successful_payment ON payments(rental_id) WHERE status='succeeded';
CREATE UNIQUE INDEX one_open_maintenance ON maintenance(vehicle_id) WHERE closed_at IS NULL;
