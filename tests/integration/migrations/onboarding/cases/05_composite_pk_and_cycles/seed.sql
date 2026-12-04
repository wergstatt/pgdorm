INSERT INTO guests (name) VALUES ('Ada'), ('Grace');
INSERT INTO amenities (label) VALUES ('admin'), ('editor');
INSERT INTO guest_amenities (guest_id, amenity_id) VALUES (1, 1), (1, 2), (2, 2);
INSERT INTO countries (iso_code, title) VALUES ('DE', 'Germany'), ('US', 'United States');
INSERT INTO regions (id, parent_id, title) VALUES (1, NULL, 'Root'), (2, 1, 'Child');
