-- Definitions stay for historical consumers until phase 9. Backend uses ORM.
DO $$ DECLARE routine regprocedure; BEGIN
    FOR routine IN SELECT oid::regprocedure FROM pg_proc WHERE pronamespace=current_schema()::regnamespace
        AND proname IN ('offer_operation','list_offers','save_promocode','promocode_card',
                        'assign_promocode','list_promocodes','available_vehicle_tariffs')
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC',routine);
        IF EXISTS(SELECT FROM pg_roles WHERE rolname='carsharing_api') THEN
            EXECUTE format('REVOKE ALL ON FUNCTION %s FROM carsharing_api',routine);
        END IF;
    END LOOP;
END $$;
