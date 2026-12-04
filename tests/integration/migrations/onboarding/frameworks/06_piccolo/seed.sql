INSERT INTO migration (name) VALUES ('2026-11-28T12:00:00:000000');
INSERT INTO room_category (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitory (email) VALUES ('fiona@example.com');
INSERT INTO amenity (name) VALUES ('piccolo');
INSERT INTO room (dormitory_id, category_id, nightly_eur) VALUES (1, 1, 64.00);
INSERT INTO room_amenity (room_id, amenity_id) VALUES (1, 1);
