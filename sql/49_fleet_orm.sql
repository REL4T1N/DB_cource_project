-- Keep historical definitions; only ORM services now expose these operations.
DO $$ DECLARE routine regprocedure; BEGIN
    FOR routine IN SELECT oid::regprocedure FROM pg_proc WHERE pronamespace=current_schema()::regnamespace
        AND proname IN ('save_brand','save_model','get_catalog_entry','delete_catalog_entry','list_catalog',
                       'create_vehicle','patch_vehicle','delete_vehicle','get_vehicle_card','list_vehicles')
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC',routine);
        IF EXISTS(SELECT FROM pg_roles WHERE rolname='carsharing_api') THEN
            EXECUTE format('REVOKE ALL ON FUNCTION %s FROM carsharing_api',routine);
        END IF;
    END LOOP;
END $$;
