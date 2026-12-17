-- pgdorm wire transcript · example `partitioning_door_events`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 15

-- flush 1 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS security.door_event_2026_05 PARTITION OF security.door_event FOR VALUES FROM ('2026-05-01T00:00:00+00:00') TO ('2026-06-01T00:00:00+00:00')

-- flush 2 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS security.door_event_2026_05 PARTITION OF security.door_event FOR VALUES FROM ('2026-05-01T00:00:00+00:00') TO ('2026-06-01T00:00:00+00:00')

-- flush 3 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS security.door_event_2026_06 PARTITION OF security.door_event FOR VALUES FROM ('2026-06-01T00:00:00+00:00') TO ('2026-07-01T00:00:00+00:00')

-- flush 4 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS security.door_event_default PARTITION OF security.door_event DEFAULT

-- flush 5 · 1 RTT
-- [1] → 3 affected
INSERT INTO security.door_event (scanned_at, dormitory_id, room_id, badge_code, species_type_id, granted, weight_kg, tariff_eur, tags)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9), ($10, $11, $12, $13, $14, $15, $16, $17, $18), ($19, $20, $21, $22, $23, $24, $25, $26, $27)

-- flush 6 · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM security.door_event

-- flush 7 · 1 RTT
-- [1] → 1 row
SELECT door_event_id, scanned_at, dormitory_id, room_id, badge_code, species_type_id, granted, weight_kg, tariff_eur, tags
FROM security.door_event
WHERE scanned_at >= $1 AND scanned_at < $2
ORDER BY scanned_at ASC
/* op:examples.partition_june_only */

-- flush 8 · 1 RTT
-- [1] → 1 row
SELECT badge_code
FROM security.door_event_default
ORDER BY scanned_at ASC

-- flush 9 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS security.security_alert_east PARTITION OF security.security_alert FOR VALUES IN ('east')

-- flush 10 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS security.security_alert_other PARTITION OF security.security_alert DEFAULT

-- flush 11 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS security.keycard_issue_0 PARTITION OF security.keycard_issue FOR VALUES WITH (MODULUS 2, REMAINDER 0)

-- flush 12 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS security.keycard_issue_1 PARTITION OF security.keycard_issue FOR VALUES WITH (MODULUS 2, REMAINDER 1)

-- flush 13 · 1 RTT
-- [1] → 2 affected
INSERT INTO security.security_alert (logged_by, shift_code, wing, dormitory_id, message)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4
FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)
ORDER BY u.ord

-- flush 14 · 1 RTT
-- [1] → 1 row
SELECT message, logged_by
FROM security.security_alert
WHERE wing = $1

-- flush 15 · 1 RTT
-- [1] → 3 affected
INSERT INTO security.keycard_issue (logged_by, shift_code, guest_id, badge_code)
SELECT u.c0, u.c1, u.c2, u.c3
FROM unnest($1, $2, $3, $4) WITH ORDINALITY AS u(c0, c1, c2, c3, ord)
ORDER BY u.ord
