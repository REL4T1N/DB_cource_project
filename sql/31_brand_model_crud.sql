-- Administrative catalog writes are available only through checked functions.
CREATE FUNCTION save_brand(p_actor_id bigint,p_id bigint,p_name text)
RETURNS TABLE (card jsonb)
LANGUAGE plpgsql AS $$
DECLARE saved brands%ROWTYPE; constraint_name text;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF nullif(btrim(p_name),'') IS NULL OR (p_id IS NOT NULL AND p_id<=0) THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE';
    END IF;
    IF p_id IS NULL THEN
        INSERT INTO brands(name) VALUES (btrim(p_name)) RETURNING * INTO saved;
    ELSE
        PERFORM id FROM brands WHERE id=p_id FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
        IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
            RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
        END IF;
        UPDATE brands SET name=btrim(p_name) WHERE id=p_id RETURNING * INTO saved;
    END IF;
    RETURN QUERY SELECT to_jsonb(saved);
EXCEPTION WHEN unique_violation THEN
    GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
    IF constraint_name='brands_name_normalized' THEN
        RAISE EXCEPTION USING MESSAGE='RESOURCE_EXISTS', DETAIL='{"field":"name"}';
    END IF;
    RAISE;
END;
$$;

CREATE FUNCTION save_model(p_actor_id bigint,p_id bigint,p_brand_id bigint,p_name text,p_category text)
RETURNS TABLE (card jsonb)
LANGUAGE plpgsql AS $$
DECLARE before_model models%ROWTYPE; saved models%ROWTYPE; constraint_name text;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF (p_id IS NOT NULL AND p_id<=0) OR (p_brand_id IS NOT NULL AND p_brand_id<=0)
       OR (p_name IS NOT NULL AND btrim(p_name)='')
       OR (p_category IS NOT NULL AND p_category !~ '^[A-Z][A-Z0-9]*$')
       OR num_nonnulls(p_brand_id,p_name,p_category)=0
       OR (p_id IS NULL AND num_nonnulls(p_brand_id,p_name,p_category)<>3) THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE';
    END IF;
    IF p_id IS NULL THEN
        INSERT INTO models(brand_id,name,category) VALUES (p_brand_id,btrim(p_name),p_category)
            RETURNING * INTO saved;
    ELSE
        -- start_rental holds vehicle -> model FOR SHARE through COMMIT. Take only
        -- the model lock here, then read history in a fresh READ COMMITTED snapshot.
        -- Never lock vehicles after the model: that would invert the start order.
        SELECT * INTO before_model FROM models WHERE id=p_id FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
        IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
            RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
        END IF;
        IF (coalesce(p_brand_id,before_model.brand_id)<>before_model.brand_id
            OR coalesce(p_category,before_model.category)<>before_model.category)
           AND EXISTS(SELECT FROM rentals r JOIN vehicles v ON v.id=r.vehicle_id WHERE v.model_id=p_id) THEN
            RAISE EXCEPTION USING MESSAGE='HISTORY_CONFLICT';
        END IF;
        UPDATE models SET brand_id=coalesce(p_brand_id,before_model.brand_id),
            name=coalesce(btrim(p_name),before_model.name), category=coalesce(p_category,before_model.category)
            WHERE id=p_id RETURNING * INTO saved;
    END IF;
    RETURN QUERY SELECT to_jsonb(saved);
EXCEPTION
    WHEN unique_violation THEN
        GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
        IF constraint_name='models_name_normalized' THEN
            RAISE EXCEPTION USING MESSAGE='RESOURCE_EXISTS', DETAIL='{"field":"name"}';
        END IF;
        RAISE;
    WHEN foreign_key_violation THEN
        GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
        IF constraint_name='models_brand_id_fkey' THEN
            RAISE EXCEPTION USING MESSAGE='INVALID_REFERENCE', DETAIL='{"field":"brand_id"}';
        END IF;
        RAISE;
END;
$$;

CREATE FUNCTION get_catalog_entry(p_actor_id bigint,p_collection text,p_id bigint)
RETURNS TABLE (card jsonb)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_collection IS NULL OR p_collection NOT IN ('brands','models') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE';
    END IF;
    RETURN QUERY EXECUTE format('SELECT to_jsonb(c) FROM %I c WHERE id=$1',p_collection) USING p_id;
    IF NOT FOUND THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
END;
$$;

CREATE FUNCTION delete_catalog_entry(p_actor_id bigint,p_collection text,p_id bigint)
RETURNS TABLE (deleted_id bigint)
LANGUAGE plpgsql AS $$
DECLARE constraint_name text;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_collection IS NULL OR p_collection NOT IN ('brands','models') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_RESOURCE';
    END IF;
    EXECUTE format('SELECT id FROM %I WHERE id=$1 FOR UPDATE',p_collection) INTO deleted_id USING p_id;
    IF deleted_id IS NULL THEN RAISE EXCEPTION USING MESSAGE='NOT_FOUND'; END IF;
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    EXECUTE format('DELETE FROM %I WHERE id=$1',p_collection) USING p_id;
    RETURN NEXT;
EXCEPTION WHEN foreign_key_violation THEN
    GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
    IF (p_collection='brands' AND constraint_name='models_brand_id_fkey')
       OR (p_collection='models' AND constraint_name='vehicles_model_id_fkey') THEN
        RAISE EXCEPTION USING MESSAGE='RESOURCE_IN_USE';
    END IF;
    RAISE;
END;
$$;

CREATE FUNCTION list_catalog(p_actor_id bigint,p_collection text,p_name text,p_brand_id bigint,p_category text,
                             p_limit integer,p_offset bigint,p_sort text)
RETURNS TABLE (items jsonb,total bigint)
LANGUAGE plpgsql STABLE AS $$
DECLARE filters text := ''; sort_column text; sort_direction text;
BEGIN
    IF NOT EXISTS(SELECT FROM users WHERE id=p_actor_id AND role='admin') THEN
        RAISE EXCEPTION USING MESSAGE='FORBIDDEN';
    END IF;
    IF p_collection IS NULL OR p_collection NOT IN ('brands','models')
       OR (p_collection='brands' AND (p_brand_id IS NOT NULL OR p_category IS NOT NULL))
       OR (p_brand_id IS NOT NULL AND p_brand_id<=0)
       OR (p_category IS NOT NULL AND p_category !~ '^[A-Z][A-Z0-9]*$') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY';
    END IF;
    IF p_limit IS NULL OR p_limit<1 OR p_limit>100 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"limit"}';
    END IF;
    IF p_offset IS NULL OR p_offset<0 THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"offset"}';
    END IF;
    IF p_sort IS NULL OR p_sort NOT IN ('id','-id','name','-name') THEN
        RAISE EXCEPTION USING MESSAGE='INVALID_QUERY', DETAIL='{"field":"sort"}';
    END IF;
    sort_column := ltrim(p_sort,'-');
    sort_direction := CASE WHEN left(p_sort,1)='-' THEN 'DESC' ELSE 'ASC' END;
    IF p_collection='models' THEN
        filters := ' AND ($2 IS NULL OR c.brand_id=$2) AND ($3 IS NULL OR c.category=$3)';
    END IF;
    RETURN QUERY EXECUTE format($query$
        WITH eligible AS MATERIALIZED (
            SELECT c.* FROM %I c WHERE ($1 IS NULL OR strpos(lower(c.name),lower($1))>0) %s
        ), ordered AS (
            SELECT e.*,row_number() OVER (ORDER BY %I %s,id ASC) AS position FROM eligible e
        ), page AS (SELECT * FROM ordered ORDER BY position LIMIT $4 OFFSET $5)
        SELECT coalesce(jsonb_agg(to_jsonb(p)-'position' ORDER BY p.position),'[]'::jsonb),
            (SELECT count(*) FROM eligible) FROM page p
        $query$,p_collection,filters,sort_column,sort_direction)
        USING p_name,p_brand_id,p_category,p_limit,p_offset;
END;
$$;

REVOKE ALL ON FUNCTION save_brand(bigint,bigint,text), save_model(bigint,bigint,bigint,text,text),
    get_catalog_entry(bigint,text,bigint), delete_catalog_entry(bigint,text,bigint),
    list_catalog(bigint,text,text,bigint,text,integer,bigint,text) FROM PUBLIC;
