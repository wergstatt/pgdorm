INSERT INTO migratehistory (name) VALUES ('001_initial');
INSERT INTO orderstatus (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO account (email) VALUES ('gus@example.com');
INSERT INTO tag (name) VALUES ('sync');
INSERT INTO "order" (account_id, status_id, total_eur) VALUES (1, 2, 88.50);
INSERT INTO ordertag (order_id, tag_id) VALUES (1, 1);
