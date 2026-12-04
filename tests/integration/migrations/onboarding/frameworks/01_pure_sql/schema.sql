CREATE TABLE room_categories (
    id INTEGER PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE dormitories (
    id BIGSERIAL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE rooms (
    id BIGSERIAL PRIMARY KEY,
    dormitory_id BIGINT NOT NULL REFERENCES dormitories(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES room_categories(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    placed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_rooms_meta_gin ON rooms USING gin (meta);

CREATE TABLE amenities (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE room_amenities (
    room_id BIGINT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    amenity_id BIGINT NOT NULL REFERENCES amenities(id) ON DELETE CASCADE,
    PRIMARY KEY (room_id, amenity_id)
);

CREATE VIEW v_open_rooms AS
SELECT r.id, a.email, r.nightly_eur
FROM rooms r
JOIN dormitories a ON a.id = r.dormitory_id
JOIN room_categories s ON s.id = r.category_id
WHERE s.code = 'bunk';
