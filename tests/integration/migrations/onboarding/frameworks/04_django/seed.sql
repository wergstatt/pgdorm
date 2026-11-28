INSERT INTO django_migrations (app, name) VALUES ('billing', '0001_initial');
INSERT INTO django_content_type (app_label, model) VALUES ('billing', 'order');
INSERT INTO billing_orderstatus (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO billing_account (email) VALUES ('dana@example.com');
INSERT INTO billing_tag (name) VALUES ('enterprise');
INSERT INTO billing_order (account_id, status_id, total_eur) VALUES (1, 2, 499.00);
INSERT INTO billing_order_tags (order_id, tag_id) VALUES (1, 1);
