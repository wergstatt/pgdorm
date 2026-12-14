-- pgdorm wire transcript · example `cookbook_disputed_folio_archival`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 5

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

-- flush 5 · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM desk.booking
WHERE dormitory_id = $1
-- [2] → 1 row
SELECT sum(payment.amount)
FROM desk.payment
JOIN desk.booking USING (booking_id)
WHERE booking.dormitory_id = $1
-- [3] → 1 row
SELECT count(*)
FROM desk.guest_review
