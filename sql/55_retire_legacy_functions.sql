-- Phase 9: retire business/read entry points after all consumers use ORM.
-- Explicit signatures; RESTRICT is intentional. Preserve audit, guards and reports.
DROP FUNCTION start_rental(bigint,bigint,bigint,bigint[],text,uuid);
DROP FUNCTION finish_rental(bigint,bigint,integer,smallint,uuid);
DROP FUNCTION retry_payment(bigint,bigint,uuid);
DROP FUNCTION open_maintenance(bigint,bigint,text,uuid);
DROP FUNCTION close_maintenance(bigint,bigint,integer,smallint,uuid);
DROP FUNCTION register_client(text,date,text,text,text);
DROP FUNCTION find_account_credentials(text);
DROP FUNCTION provision_admin(text,date,text,text,text);
DROP FUNCTION list_verifications(bigint,text,integer,bigint,text);
DROP FUNCTION submit_driving_license(bigint,text,date,date,text[]);
DROP FUNCTION decide_verification(bigint,bigint,text,integer,text);
DROP FUNCTION available_vehicle_tariffs(bigint,bigint);
DROP FUNCTION list_maintenance(bigint,text,bigint,text,integer,bigint,text);
DROP FUNCTION get_maintenance_card(bigint,bigint);
DROP FUNCTION set_client_block(bigint,bigint,integer,boolean,text);
DROP FUNCTION save_brand(bigint,bigint,text);
DROP FUNCTION save_model(bigint,bigint,bigint,text,text);
DROP FUNCTION get_catalog_entry(bigint,text,bigint);
DROP FUNCTION delete_catalog_entry(bigint,text,bigint);
DROP FUNCTION list_catalog(bigint,text,text,bigint,text,integer,bigint,text);
DROP FUNCTION create_vehicle(bigint,bigint,text,text,integer,text,integer,integer,timestamptz);
DROP FUNCTION patch_vehicle(bigint,bigint,bigint,text,text,integer,text);
DROP FUNCTION delete_vehicle(bigint,bigint);
DROP FUNCTION get_vehicle_card(bigint,bigint);
DROP FUNCTION list_vehicles(bigint,bigint,bigint,text,text,integer,bigint,text);
DROP FUNCTION offer_operation(bigint,text,text,bigint,jsonb);
DROP FUNCTION list_offers(bigint,text,text,boolean,integer,bigint,text);
DROP FUNCTION save_promocode(bigint,bigint,text,numeric,timestamptz,timestamptz,boolean);
DROP FUNCTION promocode_card(bigint,bigint,boolean);
DROP FUNCTION assign_promocode(bigint,bigint,bigint);
DROP FUNCTION list_promocodes(bigint,boolean,text,boolean,integer,bigint,text);
DROP FUNCTION calculate_price(numeric,integer,text,numeric,numeric,numeric);
DROP FUNCTION simulate_payment(numeric);
DROP FUNCTION get_user_profile(bigint);
DROP FUNCTION get_verification_card(bigint,bigint);

-- Survives deletion of ledger rows: preflight must refuse to replay history.
ALTER TABLE users ADD CONSTRAINT orm_cutover_55 CHECK (id IS NOT NULL);
