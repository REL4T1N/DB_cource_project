CREATE FUNCTION offer_operation(actor bigint,collection text,action text,entry_id bigint,payload jsonb)
RETURNS TABLE(card jsonb) LANGUAGE plpgsql AS $$
DECLARE saved jsonb; price_field text; constraint_name text; amount numeric; statement text;
BEGIN
 IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 IF collection IS NULL OR collection NOT IN ('tariffs','services') OR action IS NULL OR action NOT IN ('save','get','delete') THEN RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE'; END IF;
 price_field := CASE WHEN collection='tariffs' THEN 'unit_rate' ELSE 'price' END;
 IF action='save' THEN
  IF payload IS NULL OR jsonb_typeof(payload)<>'object' OR payload='{}'::jsonb OR EXISTS(SELECT FROM jsonb_each(payload) e WHERE e.key NOT IN ('name','enabled',price_field) AND NOT(collection='tariffs' AND e.key='billing_mode')) THEN RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE'; END IF;
  IF EXISTS(SELECT FROM jsonb_each(payload) e WHERE e.value='null'::jsonb)
    OR (payload ? 'name' AND (jsonb_typeof(payload->'name')<>'string' OR btrim(payload->>'name')=''))
    OR (payload ? 'enabled' AND jsonb_typeof(payload->'enabled')<>'boolean')
    OR (payload ? 'billing_mode' AND payload->>'billing_mode' NOT IN ('minute','km')) THEN RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE'; END IF;
  IF payload ? price_field THEN
   IF jsonb_typeof(payload->price_field)<>'string' OR (payload->>price_field) !~ '^[0-9]+(\.[0-9]{1,2})?$' THEN RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE'; END IF;
   amount := (payload->>price_field)::numeric;
   IF amount>999999999999.99 OR (collection='tariffs' AND amount<=0) THEN RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE'; END IF;
  END IF;
 END IF;
 IF entry_id IS NOT NULL THEN
  EXECUTE format('SELECT to_jsonb(t) FROM %I t WHERE id=$1 FOR UPDATE',collection) INTO saved USING entry_id;
  IF saved IS NULL THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
  IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 ELSIF action<>'save' THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND';
 END IF;
 IF action='delete' THEN
  EXECUTE format('DELETE FROM %I WHERE id=$1',collection) USING entry_id;
 ELSIF action='save' THEN
  IF entry_id IS NULL THEN
   IF NOT(payload ? 'name' AND payload ? price_field) OR (collection='tariffs' AND NOT payload ? 'billing_mode') THEN RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE'; END IF;
   IF collection='tariffs' THEN
    INSERT INTO tariffs(name,billing_mode,unit_rate,enabled) VALUES(btrim(payload->>'name'),payload->>'billing_mode',amount,coalesce((payload->>'enabled')::boolean,true)) RETURNING to_jsonb(tariffs.*) INTO saved;
   ELSE
    INSERT INTO services(name,price,enabled) VALUES(btrim(payload->>'name'),amount,coalesce((payload->>'enabled')::boolean,true)) RETURNING to_jsonb(services.*) INTO saved;
   END IF;
  ELSE
   statement := format('UPDATE %I SET name=coalesce($2,name),enabled=coalesce($3,enabled),%I=coalesce($4,%I)',collection,price_field,price_field);
   IF collection='tariffs' THEN statement := statement || ',billing_mode=coalesce($5,billing_mode)'; END IF;
   statement := statement || format(' WHERE id=$1 RETURNING to_jsonb(%I.*)',collection);
   EXECUTE statement INTO saved USING entry_id,btrim(payload->>'name'),(payload->>'enabled')::boolean,amount,payload->>'billing_mode';
  END IF;
 END IF;
 RETURN QUERY SELECT saved;
EXCEPTION
 WHEN unique_violation THEN
  GET STACKED DIAGNOSTICS constraint_name=CONSTRAINT_NAME;
  IF constraint_name IN ('tariffs_name_key','services_name_key') THEN RAISE EXCEPTION USING MESSAGE='RESOURCE_EXISTS'; END IF; RAISE;
 WHEN foreign_key_violation THEN
  GET STACKED DIAGNOSTICS constraint_name=CONSTRAINT_NAME;
  IF constraint_name IN ('rentals_tariff_id_fkey','rental_services_service_id_fkey') THEN RAISE EXCEPTION USING MESSAGE='RESOURCE_IN_USE'; END IF; RAISE;
END $$;
CREATE FUNCTION list_offers(actor bigint,collection text,filter_name text,filter_enabled boolean,page_limit integer,page_offset bigint,sort text)
RETURNS TABLE(items jsonb,total bigint) LANGUAGE plpgsql STABLE AS $$
DECLARE price_field text; sort_column text;
BEGIN
 IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 IF collection IS NULL OR collection NOT IN ('tariffs','services') THEN RAISE EXCEPTION USING MESSAGE='INVALID_QUERY'; END IF;
 price_field := CASE WHEN collection='tariffs' THEN 'unit_rate' ELSE 'price' END;
 sort_column := ltrim(sort,'-');
 IF sort IS NULL OR sort NOT IN ('id','-id','name','-name',price_field,'-'||price_field) OR page_limit IS NULL OR page_limit NOT BETWEEN 1 AND 100 OR page_offset IS NULL OR page_offset<0 THEN RAISE EXCEPTION USING MESSAGE='INVALID_QUERY'; END IF;
 RETURN QUERY EXECUTE format('WITH eligible AS MATERIALIZED(SELECT * FROM %I WHERE ($1 IS NULL OR strpos(lower(name),lower($1))>0) AND ($2 IS NULL OR enabled=$2)), ordered AS(SELECT e.*,row_number() OVER(ORDER BY %I %s,id ASC) AS position FROM eligible e), page AS(SELECT * FROM ordered ORDER BY position LIMIT $3 OFFSET $4) SELECT coalesce(jsonb_agg(to_jsonb(p)-''position'' ORDER BY position),''[]''::jsonb),(SELECT count(*) FROM eligible) FROM page p',collection,sort_column,CASE WHEN left(sort,1)='-' THEN 'DESC' ELSE 'ASC' END) USING filter_name,filter_enabled,page_limit,page_offset;
END $$;
REVOKE ALL ON FUNCTION offer_operation(bigint,text,text,bigint,jsonb),list_offers(bigint,text,text,boolean,integer,bigint,text) FROM PUBLIC;
