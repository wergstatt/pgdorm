INSERT INTO alembic_version (version_num) VALUES ('20261128_0001');
INSERT INTO order_statuses (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO accounts (email) VALUES ('alice@example.com');
INSERT INTO orders (account_id, status_id, total_eur) VALUES (1, 2, 79.00);
INSERT INTO tags (name) VALUES ('annual');
INSERT INTO order_tags (order_id, tag_id) VALUES (1, 1);
