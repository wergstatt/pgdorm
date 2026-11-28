INSERT INTO users (name) VALUES ('Ada'), ('Grace');
INSERT INTO roles (label) VALUES ('admin'), ('editor');
INSERT INTO user_roles (user_id, role_id) VALUES (1, 1), (1, 2), (2, 2);
INSERT INTO countries (iso_code, title) VALUES ('DE', 'Germany'), ('US', 'United States');
INSERT INTO categories (id, parent_id, title) VALUES (1, NULL, 'Root'), (2, 1, 'Child');
