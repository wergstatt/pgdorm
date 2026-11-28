CREATE TABLE order_statuses (
    id INTEGER PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE accounts (
    id BIGSERIAL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE orders (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    status_id INTEGER NOT NULL REFERENCES order_statuses(id),
    total_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    placed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_orders_meta_gin ON orders USING gin (meta);

CREATE TABLE tags (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE order_tags (
    order_id BIGINT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    tag_id BIGINT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (order_id, tag_id)
);

CREATE VIEW v_open_orders AS
SELECT o.id, a.email, o.total_eur
FROM orders o
JOIN accounts a ON a.id = o.account_id
JOIN order_statuses s ON s.id = o.status_id
WHERE s.code = 'pending';
