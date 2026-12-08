CREATE FUNCTION save_promocode(actor bigint,entry_id bigint,new_code text,new_percent numeric,new_from timestamptz,new_until timestamptz,new_enabled boolean)
RETURNS TABLE(card jsonb) LANGUAGE plpgsql AS $$
DECLARE previous promocodes%ROWTYPE; saved promocodes%ROWTYPE; constraint_name text;
BEGIN
 IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 IF entry_id IS NOT NULL THEN
  SELECT * INTO previous FROM promocodes WHERE id=entry_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
  IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 ELSE
  IF num_nonnulls(new_code,new_percent,new_from,new_until)<>4 THEN RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE'; END IF;
 END IF;
 IF num_nonnulls(new_code,new_percent,new_from,new_until,new_enabled)=0
 OR (new_code IS NOT NULL AND btrim(new_code)='')
 OR (new_percent IS NOT NULL AND (new_percent<=0 OR new_percent>100 OR new_percent<>round(new_percent,2)))
 OR NOT isfinite(coalesce(new_from,previous.valid_from)) OR NOT isfinite(coalesce(new_until,previous.valid_until))
 OR coalesce(new_until,previous.valid_until)<=coalesce(new_from,previous.valid_from) THEN RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE'; END IF;
 IF entry_id IS NULL THEN
  INSERT INTO promocodes(code,percent,valid_from,valid_until,enabled) VALUES(upper(btrim(new_code)),new_percent,new_from,new_until,coalesce(new_enabled,true)) RETURNING * INTO saved;
 ELSE
  UPDATE promocodes SET code=coalesce(upper(btrim(new_code)),previous.code),percent=coalesce(new_percent,previous.percent),valid_from=coalesce(new_from,previous.valid_from),valid_until=coalesce(new_until,previous.valid_until),enabled=coalesce(new_enabled,previous.enabled) WHERE id=entry_id RETURNING * INTO saved;
 END IF;
 RETURN QUERY SELECT to_jsonb(saved);
EXCEPTION WHEN unique_violation THEN
 GET STACKED DIAGNOSTICS constraint_name=CONSTRAINT_NAME;
 IF constraint_name='promocodes_code_key' THEN RAISE EXCEPTION USING MESSAGE='RESOURCE_EXISTS'; END IF; RAISE;
END $$;
CREATE FUNCTION promocode_card(actor bigint,entry_id bigint,remove boolean)
RETURNS TABLE(card jsonb) LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 SELECT to_jsonb(p) INTO card FROM promocodes p WHERE id=entry_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
 IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 IF remove THEN DELETE FROM promocodes WHERE id=entry_id; END IF;
 RETURN NEXT;
EXCEPTION WHEN foreign_key_violation THEN
 IF EXISTS(SELECT FROM user_promocodes WHERE promocode_id=entry_id) THEN RAISE EXCEPTION USING MESSAGE='RESOURCE_IN_USE'; END IF; RAISE;
END $$;
CREATE FUNCTION assign_promocode(actor bigint,recipient bigint,promo_id bigint)
RETURNS TABLE(card jsonb) LANGUAGE plpgsql AS $$
DECLARE recipient_role text; constraint_name text;
BEGIN
 IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 SELECT role INTO recipient_role FROM users WHERE id=recipient FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
 IF NOT EXISTS(SELECT FROM users WHERE id=actor AND role='admin') THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 IF recipient_role<>'client' THEN RAISE EXCEPTION USING MESSAGE='INVALID_RECIPIENT'; END IF;
 PERFORM id FROM promocodes WHERE id=promo_id FOR KEY SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
 INSERT INTO user_promocodes(user_id,promocode_id,assigned_at) VALUES(recipient,promo_id,clock_timestamp()) RETURNING to_jsonb(user_promocodes.*) INTO card;
 RETURN NEXT;
EXCEPTION WHEN unique_violation THEN
 GET STACKED DIAGNOSTICS constraint_name=CONSTRAINT_NAME;
 IF constraint_name='user_promocodes_pkey' THEN RAISE EXCEPTION USING MESSAGE='PROMOCODE_ALREADY_ASSIGNED'; END IF; RAISE;
END $$;
CREATE FUNCTION list_promocodes(actor bigint,personal boolean,filter_code text,filter_enabled boolean,page_limit integer,page_offset bigint,sort text)
RETURNS TABLE(items jsonb,total bigint) LANGUAGE plpgsql STABLE AS $$
DECLARE sort_column text;
BEGIN
 IF personal IS NULL OR NOT EXISTS(SELECT FROM users WHERE id=actor AND role=CASE WHEN personal THEN 'client' ELSE 'admin' END) THEN RAISE EXCEPTION USING MESSAGE='FORBIDDEN'; END IF;
 IF page_limit IS NULL OR page_limit NOT BETWEEN 1 AND 100 OR page_offset IS NULL OR page_offset<0 OR sort IS NULL OR sort NOT IN ('id','-id','code','-code','valid_until','-valid_until') OR (personal AND (sort NOT IN ('id','-id') OR filter_code IS NOT NULL OR filter_enabled IS NOT NULL)) THEN RAISE EXCEPTION USING MESSAGE='INVALID_QUERY'; END IF;
 sort_column:=ltrim(sort,'-');
 RETURN QUERY EXECUTE format('WITH eligible AS MATERIALIZED(SELECT p.*,CASE WHEN $2 THEN jsonb_build_object(''assigned_at'',up.assigned_at,''used_at'',up.used_at,''rental_id'',up.rental_id) ELSE ''{}''::jsonb END AS assignment FROM promocodes p LEFT JOIN user_promocodes up ON up.promocode_id=p.id AND up.user_id=$1 WHERE (NOT $2 OR up.user_id IS NOT NULL) AND ($3 IS NULL OR p.code=upper(btrim($3))) AND ($4 IS NULL OR p.enabled=$4)), ordered AS(SELECT e.*,row_number() OVER(ORDER BY %I %s,id ASC) AS position FROM eligible e), page AS(SELECT * FROM ordered ORDER BY position LIMIT $5 OFFSET $6) SELECT coalesce(jsonb_agg((to_jsonb(p)-''position''-''assignment'')||assignment ORDER BY position),''[]''::jsonb),(SELECT count(*) FROM eligible) FROM page p',sort_column,CASE WHEN left(sort,1)='-' THEN 'DESC' ELSE 'ASC' END) USING actor,personal,filter_code,filter_enabled,page_limit,page_offset;
END $$;
REVOKE ALL ON FUNCTION save_promocode(bigint,bigint,text,numeric,timestamptz,timestamptz,boolean),promocode_card(bigint,bigint,boolean),assign_promocode(bigint,bigint,bigint),list_promocodes(bigint,boolean,text,boolean,integer,bigint,text) FROM PUBLIC;
