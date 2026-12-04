CREATE TABLE guests (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    tags TEXT[] NOT NULL DEFAULT '{}',
    active BOOLEAN NOT NULL DEFAULT true
);

CREATE INDEX idx_guests_tags_gin ON guests USING gin (tags);
CREATE INDEX idx_guests_lower_email ON guests (lower(email));
CREATE INDEX idx_guests_active_inc ON guests (active) INCLUDE (email);

CREATE FUNCTION touch_guest_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.email := trim(NEW.email);
    RETURN NEW;
END;
$$;

CREATE PROCEDURE noop_guest_proc()
LANGUAGE sql AS $$
    SELECT 1;
$$;

CREATE TRIGGER trg_guests_touch
BEFORE INSERT OR UPDATE ON guests
FOR EACH ROW EXECUTE FUNCTION touch_guest_fn();

CREATE VIEW v_active_guests AS
SELECT id, email FROM guests WHERE active;

CREATE MATERIALIZED VIEW mv_guest_counts AS
SELECT count(*) AS total FROM guests;
