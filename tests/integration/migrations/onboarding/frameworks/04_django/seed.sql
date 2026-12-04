INSERT INTO django_migrations (app, name) VALUES ('billing', '0001_initial');
INSERT INTO django_content_type (app_label, model) VALUES ('billing', 'order');
INSERT INTO dorm_roomcategory (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dorm_dormitory (email) VALUES ('dana@example.com');
INSERT INTO dorm_amenity (name) VALUES ('enterprise');
INSERT INTO dorm_room (dormitory_id, category_id, nightly_eur) VALUES (1, 2, 499.00);
INSERT INTO dorm_room_amenitys (room_id, amenity_id) VALUES (1, 1);
