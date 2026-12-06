-- pgdorm wire transcript · example `cookbook_disputed_folio_archival`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 7

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT guest_review_id, guest_id, title, score
FROM desk.guest_review
WHERE score < $1
ORDER BY guest_review_id ASC

-- flush 2 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO desk.guest_review_archive (guest_id, title, score)
SELECT guest_id, title, score
FROM desk.guest_review
WHERE score < $1
RETURNING guest_review_archive_id, title, score

-- flush 3 · 1 RTT
-- [1] → 1 affected
DELETE FROM desk.guest_review
WHERE score < $1

-- flush 4 · 1 RTT
-- [1]
COMMIT

-- flush 5 · 1 RTT · error 23001
-- [1]
DELETE FROM desk.guest_review_archive
WHERE guest_review_archive_id = $1

-- flush 6 · 1 RTT
-- [1]
REFRESH MATERIALIZED VIEW CONCURRENTLY desk.dormitory_revenue

-- flush 7 · 1 RTT
-- [1] → 1 row
SELECT dormitory_id, booking_count
FROM desk.dormitory_headcount
WHERE dormitory_id = $1
-- [2] → 1 row
SELECT dormitory_id, payment_count, total_revenue
FROM desk.dormitory_revenue
WHERE dormitory_id = $1
