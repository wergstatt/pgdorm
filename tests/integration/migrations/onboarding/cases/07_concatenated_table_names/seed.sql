INSERT INTO roomcategory (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'cancelled');
INSERT INTO dormitory (email) VALUES ('gus@example.com');
INSERT INTO frontdesknote (dormitory_id, city) VALUES (1, 'Leipzig');
INSERT INTO amenity (name) VALUES ('sync');
INSERT INTO room (dormitory_id, category_id) VALUES (1, 2);
INSERT INTO roomamenity (room_id, amenity_id) VALUES (1, 1);
