INSERT INTO alembic_version (version_num) VALUES ('20261128_0001');
INSERT INTO room_categories (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitories (email) VALUES ('carol@example.com');
INSERT INTO rooms (dormitory_id, category_id, nightly_eur) VALUES (1, 1, 35.50);
INSERT INTO amenities (name) VALUES ('self-serve');
INSERT INTO room_amenity_links (room_id, amenity_id) VALUES (1, 1);
