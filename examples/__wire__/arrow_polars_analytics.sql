-- pgdorm wire transcript · example `arrow_polars_analytics`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 1

-- flush 1 · 1 RTT
-- [1] → 3 rows
SELECT door_event_id, scanned_at, dormitory_id, room_id, badge_code, species_type_id, granted, weight_kg, tariff_eur, tags
FROM security.door_event
WHERE dormitory_id = $1 AND scanned_at >= $2 AND granted IS TRUE
ORDER BY scanned_at ASC
/* op:examples.arrow_june_scans */
