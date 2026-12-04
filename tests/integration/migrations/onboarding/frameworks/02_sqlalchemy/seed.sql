INSERT INTO alembic_version (version_num) VALUES ('20261128_0001');
INSERT INTO room_categories (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitories (email) VALUES ('lisbon@dorm.example');
INSERT INTO rooms (dormitory_id, category_id, nightly_eur) VALUES (1, 2, 79.00);
INSERT INTO amenities (name) VALUES ('annual');
INSERT INTO room_amenities (room_id, amenity_id) VALUES (1, 1);
