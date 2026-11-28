INSERT INTO order_statuses (id, slug) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO content_type (title) VALUES ('article'), ('video');
INSERT INTO invoices (status_id, content_type_id) VALUES (1, 1), (2, 2);
