CREATE TABLE base_item (
    id BIGINT PRIMARY KEY,
    label TEXT NOT NULL
);

CREATE TABLE child_item (
    extra TEXT
) INHERITS (base_item);

CREATE TABLE bookings (
    id BIGINT PRIMARY KEY,
    room_no INTEGER NOT NULL,
    span DATERANGE NOT NULL,
    EXCLUDE USING gist (room_no WITH =, span WITH &&)
);
