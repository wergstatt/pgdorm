INSERT INTO order_statuses (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO accounts (email) VALUES ('alice@example.com'), ('bob@example.com');
INSERT INTO orders (account_id, status_id, total_eur, meta)
VALUES (1, 1, 49.90, '{"channel": "web"}'), (2, 2, 120.00, '{"channel": "api"}');
INSERT INTO tags (name) VALUES ('priority'), ('eu-vat');
INSERT INTO order_tags (order_id, tag_id) VALUES (1, 1), (1, 2), (2, 2);
