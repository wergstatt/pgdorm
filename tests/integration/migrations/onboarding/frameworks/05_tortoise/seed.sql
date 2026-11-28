INSERT INTO aerich (version, app, content) VALUES ('0_20261128_init.py', 'models', '{}'::jsonb);
INSERT INTO order_statuses (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO accounts (email) VALUES ('elena@example.com');
INSERT INTO tags (name) VALUES ('async');
INSERT INTO orders (account_id, status_id, total_eur) VALUES (1, 2, 149.00);
INSERT INTO orders_tags (order_id, tag_id) VALUES (1, 1);
