CREATE TABLE accounts (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    tags TEXT[] NOT NULL DEFAULT '{}',
    active BOOLEAN NOT NULL DEFAULT true
);

CREATE INDEX idx_accounts_tags_gin ON accounts USING gin (tags);
CREATE INDEX idx_accounts_lower_email ON accounts (lower(email));
CREATE INDEX idx_accounts_active_inc ON accounts (active) INCLUDE (email);

CREATE FUNCTION touch_account_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.email := trim(NEW.email);
    RETURN NEW;
END;
$$;

CREATE PROCEDURE noop_account_proc()
LANGUAGE sql AS $$
    SELECT 1;
$$;

CREATE TRIGGER trg_accounts_touch
BEFORE INSERT OR UPDATE ON accounts
FOR EACH ROW EXECUTE FUNCTION touch_account_fn();

CREATE VIEW v_active_accounts AS
SELECT id, email FROM accounts WHERE active;

CREATE MATERIALIZED VIEW mv_account_counts AS
SELECT count(*) AS total FROM accounts;
