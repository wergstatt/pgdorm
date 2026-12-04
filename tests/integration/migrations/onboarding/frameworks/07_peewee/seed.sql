INSERT INTO migratehistory (name) VALUES ('001_initial');
INSERT INTO roomcategory (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitory (email) VALUES ('gus@example.com');
INSERT INTO amenity (name) VALUES ('sync');
INSERT INTO room (dormitory_id, category_id, nightly_eur) VALUES (1, 2, 88.50);
INSERT INTO roomamenity (room_id, amenity_id) VALUES (1, 1);
