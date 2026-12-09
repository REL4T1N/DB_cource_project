"""Проверка прав реальной роли, включая подмену search_path и временных таблиц."""
from db import SQL
from test_start_rental import SETUP, CALL

# Historical SECURITY DEFINER contract, exercised only inside a rollback fixture.
ROLES = (SQL / '13_roles.sql').read_text() + """
DO $$ DECLARE target_schema text := current_schema(); signature text; BEGIN
    -- pg_catalog первым, доверенная схема второй, pg_temp явно последним.
    -- PUBLIC и API не могут создавать объекты в доверенной схеме.
    FOREACH signature IN ARRAY ARRAY[
        'start_rental(bigint,bigint,bigint,bigint[],text,uuid)',
        'finish_rental(bigint,bigint,integer,smallint,uuid)',
        'retry_payment(bigint,bigint,uuid)',
        'open_maintenance(bigint,bigint,text,uuid)',
        'close_maintenance(bigint,bigint,integer,smallint,uuid)'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%s SECURITY DEFINER', target_schema, signature);
        EXECUTE format('ALTER FUNCTION %I.%s SET search_path = pg_catalog, %I, pg_temp',
                       target_schema, signature, target_schema);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.%s TO carsharing_api', target_schema, signature);
    END LOOP;
END $$;
"""


def test_api_only_allowed_functions_and_reading(check):
    result = check(SETUP + ROLES + ROLES + """
    SELECT bool_and(p.prosecdef AND p.proconfig IS NOT NULL)
    FROM pg_proc p WHERE p.pronamespace=current_schema()::regnamespace
      AND p.proname IN ('start_rental','finish_rental','retry_payment','open_maintenance','close_maintenance');
    SET LOCAL ROLE carsharing_api;
    SELECT count(*) FROM v_available_vehicles;
    DO $test$ DECLARE cmd text; BEGIN
      FOREACH cmd IN ARRAY ARRAY[
        'UPDATE users SET role=''admin'' WHERE id=2',
        'UPDATE vehicles SET status=''available''',
        'DELETE FROM rentals', 'DELETE FROM payments', 'DELETE FROM maintenance',
        'INSERT INTO payments(rental_id,amount,status,attempted_at,request_key) VALUES(1,1,''succeeded'',now(),gen_random_uuid())',
        'UPDATE payment_simulator_config SET decline=true',
        'SELECT simulate_payment(1)', 'SELECT calculate_price(60,0,''minute'',1,0,0)',
        'CREATE TABLE evil(id int)'
      ] LOOP
        BEGIN EXECUTE cmd; RAISE EXCEPTION 'unexpected permission: %',cmd;
        EXCEPTION WHEN insufficient_privilege THEN NULL; END;
      END LOOP;
    END $test$;
    """ + CALL + """
    RESET ROLE;
    SELECT count(*),min(status) FROM rentals WHERE user_id=2;
    """)
    assert result.splitlines()[:2] == ['t', '1']
    assert result.splitlines()[-1] == '1|active'


def test_definer_ignores_callers_schema_and_temp_objects(check):
    result = check(SETUP + ROLES + """
    CREATE TEMP TABLE users(id bigint,role text);
    INSERT INTO pg_temp.users VALUES(2,'admin');
    SET LOCAL ROLE carsharing_api;
    SET LOCAL search_path=pg_temp,public;
    """ + """
    DO $test$ DECLARE ns text; code text; BEGIN
      SELECT n.nspname INTO ns FROM pg_namespace n WHERE n.nspname LIKE 'stage_test_%'
      AND has_schema_privilege(current_user,n.oid,'USAGE');
      -- Вызов по квалифицированному имени, как в production SQL API.
      BEGIN
        EXECUTE format('SELECT * FROM %I.open_maintenance(2,1,''x'',gen_random_uuid())',ns);
        RAISE EXCEPTION 'client became admin';
      EXCEPTION WHEN raise_exception THEN
        GET STACKED DIAGNOSTICS code=MESSAGE_TEXT;
        IF code <> 'FORBIDDEN' THEN RAISE; END IF;
      END;
      EXECUTE format('SELECT * FROM %I.start_rental(2,1,1,NULL,NULL,gen_random_uuid())',ns);
    END $test$;
    RESET ROLE;
    DO $restore$ DECLARE ns text; BEGIN
      SELECT nspname INTO ns FROM pg_namespace WHERE nspname LIKE 'stage_test_%'
      AND has_schema_privilege('carsharing_api',oid,'USAGE');
      PERFORM set_config('search_path',ns,true);
    END $restore$;
    SELECT count(*) FROM rentals WHERE user_id=2;
    """)
    assert result == '1'


def test_api_finish_technical_rollback_and_retry(check):
    from test_finish_maintenance import START, FINISH
    result = check(START + ROLES + """
    CREATE TEMP TABLE saved AS SELECT
      (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM rentals t) rentals,
      (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM vehicles t) vehicles,
      (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM payments t) payments,
      (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM maintenance t) maintenance,
      (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM audit_log t) audit;
    CREATE FUNCTION fail_finish_vehicle() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='injected after payment'; END $$;
    CREATE TRIGGER fail_finish_vehicle BEFORE UPDATE ON vehicles
      FOR EACH ROW EXECUTE FUNCTION fail_finish_vehicle();
    SET LOCAL ROLE carsharing_api;
    DO $test$ BEGIN BEGIN
    """ + FINISH.replace('SELECT * FROM', 'PERFORM * FROM') + """
      RAISE EXCEPTION 'expected failure';
      EXCEPTION WHEN SQLSTATE 'XX000' THEN NULL;
    END; END $test$;
    RESET ROLE;
    SELECT rentals IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM rentals t),
      vehicles IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM vehicles t),
      payments IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM payments t),
      maintenance IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM maintenance t),
      audit IS NOT DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM audit_log t) FROM saved;
    DROP TRIGGER fail_finish_vehicle ON vehicles;
    SET LOCAL ROLE carsharing_api;
    """ + FINISH + FINISH + """
    RESET ROLE;
    SELECT status,(SELECT count(*) FROM payments WHERE rental_id=r.id),
      (SELECT count(*) FROM maintenance WHERE source_rental_id=r.id) FROM rentals r WHERE user_id=2;
    """)
    assert result.splitlines()[0] == 't|t|t|t|t'
    assert result.splitlines()[-1] == 'completed|1|1'


def test_api_payment_retry_and_admin_maintenance(check):
    from test_finish_maintenance import START, ADMIN, DECLINE, FINISH, RETRY, OPEN, CLOSE, K3
    result = check(START + ADMIN + DECLINE + ROLES + "SET LOCAL ROLE carsharing_api;\n" +
                   FINISH + """
    RESET ROLE;
    UPDATE payment_simulator_config SET decline=false;
    SET LOCAL ROLE carsharing_api;
    """ + RETRY + CLOSE + OPEN +
                   f"SELECT * FROM close_maintenance(1,2,70,15::smallint,'{K3}');" + """
    RESET ROLE;
    SELECT (SELECT status FROM vehicles WHERE id=1),
      (SELECT count(*) FROM maintenance WHERE closed_at IS NULL),
      (SELECT count(*) FROM payments WHERE rental_id=4 AND status='failed'),
      (SELECT count(*) FROM payments WHERE rental_id=4 AND status='succeeded');
    """)
    assert result.splitlines()[-1] == 'available|0|1|1'
