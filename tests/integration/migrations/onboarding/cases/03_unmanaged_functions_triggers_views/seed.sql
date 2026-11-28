INSERT INTO accounts (email, tags, active) VALUES
    ('alice@example.org', ARRAY['vip', 'beta'], true),
    ('bob@example.org', ARRAY['beta'], false);
REFRESH MATERIALIZED VIEW mv_account_counts;
