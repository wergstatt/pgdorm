INSERT INTO order_statuses (id, slug) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO order_type (title) VALUES ('standard'), ('express');
INSERT INTO accounts (email) VALUES ('ada@shop.example'), ('grace@shop.example');
INSERT INTO orders (account_id, status_id, order_type_id) VALUES (1, 1, 1), (2, 2, 2);
