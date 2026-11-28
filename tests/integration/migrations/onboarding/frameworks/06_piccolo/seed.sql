INSERT INTO migration (name) VALUES ('2026-11-28T12:00:00:000000');
INSERT INTO order_status (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO account (email) VALUES ('fiona@example.com');
INSERT INTO tag (name) VALUES ('piccolo');
INSERT INTO "order" (account_id, status_id, total_eur) VALUES (1, 1, 64.00);
INSERT INTO order_tag (order_id, tag_id) VALUES (1, 1);
