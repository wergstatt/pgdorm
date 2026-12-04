INSERT INTO aerich (version, app, content) VALUES ('0_20261128_init.py', 'models', '{}'::jsonb);
INSERT INTO room_categories (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitories (email) VALUES ('elena@example.com');
INSERT INTO amenities (name) VALUES ('async');
INSERT INTO rooms (dormitory_id, category_id, nightly_eur) VALUES (1, 2, 149.00);
INSERT INTO rooms_amenitys (room_id, amenity_id) VALUES (1, 1);
