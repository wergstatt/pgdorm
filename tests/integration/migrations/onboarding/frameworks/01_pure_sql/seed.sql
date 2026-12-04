INSERT INTO room_categories (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitories (email) VALUES ('lisbon@dorm.example'), ('porto@dorm.example');
INSERT INTO rooms (dormitory_id, category_id, nightly_eur, meta)
VALUES (1, 1, 49.90, '{"channel": "web"}'), (2, 2, 120.00, '{"channel": "api"}');
INSERT INTO amenities (name) VALUES ('mud-spa'), ('heated-floor');
INSERT INTO room_amenities (room_id, amenity_id) VALUES (1, 1), (1, 2), (2, 2);
