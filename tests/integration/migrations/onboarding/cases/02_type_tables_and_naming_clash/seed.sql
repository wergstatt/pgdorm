INSERT INTO room_categories (id, slug) VALUES (1, 'bunk'), (2, 'pod'), (3, 'cancelled');
INSERT INTO room_type (title) VALUES ('standard'), ('express');
INSERT INTO dormitories (email) VALUES ('ada@shop.example'), ('grace@shop.example');
INSERT INTO rooms (dormitory_id, category_id, room_type_id) VALUES (1, 1, 1), (2, 2, 2);
