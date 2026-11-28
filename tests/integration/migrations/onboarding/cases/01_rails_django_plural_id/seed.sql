INSERT INTO django_migrations (app, name) VALUES ('core', '0001_initial');
INSERT INTO accounts (email) VALUES ('ada@example.org'), ('grace@example.org');
INSERT INTO orders (account_id, total, paid) VALUES (1, 42.50, true), (2, 19.99, false);
