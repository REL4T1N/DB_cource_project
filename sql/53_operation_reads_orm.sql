-- Backend maintenance reads now use ORM. Definitions remain until phase 9.
REVOKE ALL ON FUNCTION list_maintenance(bigint,text,bigint,text,integer,bigint,text),
    get_maintenance_card(bigint,bigint) FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS(SELECT FROM pg_roles WHERE rolname='carsharing_api') THEN
        REVOKE ALL ON FUNCTION list_maintenance(bigint,text,bigint,text,integer,bigint,text),
            get_maintenance_card(bigint,bigint) FROM carsharing_api;
        REVOKE ALL ON v_rental_cards, v_rental_details, v_available_vehicle_catalog FROM carsharing_api;
    END IF;
END $$;
