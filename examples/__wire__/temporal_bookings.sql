-- pgdorm wire transcript · example `temporal_bookings`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 7

-- flush 1 · 1 RTT
-- [1] → 3 rows
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5
FROM unnest($1, $2, $3, $4, $5, $6) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, ord)
ORDER BY u.ord
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at

-- flush 2 · 1 RTT
-- [1] → 1 affected
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3)
-- [2] → 1 affected
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3)

-- flush 3 · 1 RTT · error 23P01
-- [1]
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3)

-- flush 4 · 1 RTT
-- [1] → 1 row
UPDATE desk.booking
SET
  stay = $1,
  updated_at = now()
WHERE booking_id = $2
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at

-- flush 5 · 1 RTT
-- [1] → 2 rows
SELECT booking.reference_code, room_assignment.stay
FROM desk.room_assignment
JOIN desk.booking USING (booking_id)
WHERE room_assignment.room_id = $1 AND room_assignment.stay && $2
ORDER BY booking.reference_code ASC

-- flush 6 · 1 RTT
-- [1] → 2 affected
INSERT INTO desk.rate (dormitory_id, room_category_type_id, valid_during, nightly_price)
SELECT u.c0, u.c1, u.c2, u.c3
FROM unnest($1, $2, $3, $4) WITH ORDINALITY AS u(c0, c1, c2, c3, ord)
ORDER BY u.ord

-- flush 7 · 1 RTT · error 23P01
-- [1]
INSERT INTO desk.rate (dormitory_id, room_category_type_id, valid_during, nightly_price)
VALUES ($1, $2, $3, $4)
