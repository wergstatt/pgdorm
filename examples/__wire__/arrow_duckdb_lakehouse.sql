-- pgdorm wire transcript · example `arrow_duckdb_lakehouse`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 1

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM security.door_event
