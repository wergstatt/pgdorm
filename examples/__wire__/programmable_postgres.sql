-- pgdorm wire transcript · example `programmable_postgres`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 12

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT dormitory_id, booking_count
FROM desk.dormitory_headcount
WHERE dormitory_id = $1

-- flush 2 · 1 RTT
-- [1]
REFRESH MATERIALIZED VIEW CONCURRENTLY desk.dormitory_revenue

-- flush 3 · 1 RTT
-- [1] → 1 row
SELECT dormitory_id, payment_count, total_revenue
FROM desk.dormitory_revenue
WHERE dormitory_id = $1

-- flush 4 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
WHERE desk.immutable_unaccent(last_name) = desk.immutable_unaccent($1)

-- flush 5 · 1 RTT
-- [1] → 1 row
SELECT desk.nightly_price($1, $2)

-- flush 6 · 1 RTT · error 23001
-- [1]
UPDATE desk.booking
SET
  reference_code = $1,
  updated_at = now()
WHERE booking_id = $2

-- flush 7 · 1 RTT
-- [1] → 1 row
INSERT INTO desk.guest_review_archive (guest_id, title, score)
VALUES ($1, $2, $3)
RETURNING guest_review_archive_id, guest_id, title, score, archived_at

-- flush 8 · 1 RTT · error 23001
-- [1]
DELETE FROM desk.guest_review_archive
WHERE guest_review_archive_id = $1

-- flush 9 · 1 RTT
-- [1] → 1 row
INSERT INTO security.security_shift (shift_code, closed_at)
VALUES ($1, $2)
RETURNING security_shift_id, shift_code, closed_at

-- flush 10 · 1 RTT
-- [1] → 1 affected
INSERT INTO security.security_alert (logged_by, shift_code, wing, dormitory_id, message)
VALUES ($1, $2, $3, $4, $5)

-- flush 11 · 1 RTT
-- [1] → 1 affected
UPDATE security.security_shift
SET closed_at = $1
WHERE security_shift_id = $2

-- flush 12 · 1 RTT · error 23001
-- [1]
INSERT INTO security.security_alert (logged_by, shift_code, wing, dormitory_id, message)
VALUES ($1, $2, $3, $4, $5)
