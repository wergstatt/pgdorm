CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL PRIMARY KEY
);

CREATE TABLE room_categories (
    id INTEGER NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE dormitories (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE rooms (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitories(id),
    category_id INTEGER NOT NULL REFERENCES room_categories(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE amenities (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE room_amenity_links (
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    amenity_id INTEGER NOT NULL REFERENCES amenities(id),
    PRIMARY KEY (room_id, amenity_id)
);
