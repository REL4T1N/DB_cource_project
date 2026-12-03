CREATE FUNCTION prevent_odometer_decrease() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.kilometrage < OLD.kilometrage THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'vehicle odometer cannot decrease';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER vehicles_odometer_monotonic
BEFORE UPDATE ON vehicles
FOR EACH ROW EXECUTE FUNCTION prevent_odometer_decrease();

CREATE FUNCTION protect_completed_rental() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    -- INSERT of completed history and active -> completed remain possible.
    -- Even an UPDATE assigning the same values is forbidden after completion.
    IF OLD.status = 'completed' THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'completed rental is immutable';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER rentals_completed_immutable
BEFORE UPDATE OR DELETE ON rentals
FOR EACH ROW EXECUTE FUNCTION protect_completed_rental();
