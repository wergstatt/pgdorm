-- pgdorm wire transcript · example `cookbook_optimistic_concurrency_and_algebra`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 8

-- flush · 1 RTT
-- [1] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1

-- flush · 1 RTT
-- [1] → 1 row
SELECT front_desk_note_id, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1

-- flush · 1 RTT
-- [1] → 1 row
UPDATE ops.front_desk_note
SET message = $1
WHERE xmin = $2 AND front_desk_note_id = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush · 1 RTT
-- [1]
UPDATE ops.front_desk_note
SET message = $1
WHERE xmin = $2 AND front_desk_note_id = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush · 1 RTT
-- [1] → 1 row
SELECT number
FROM ops.room
WHERE EXISTS (
  SELECT 1
  FROM desk.room_assignment
  WHERE room_assignment.room_id = room.room_id
)
ORDER BY number ASC
-- [2] → 11 rows
SELECT number
FROM ops.room
WHERE NOT EXISTS (
  SELECT 1
  FROM desk.room_assignment
  WHERE room_assignment.room_id = room.room_id
)
ORDER BY number ASC
-- [3] → 1 row
SELECT number
FROM ops.room
WHERE room_id IN (
  SELECT room_assignment.room_id
  FROM desk.room_assignment
  JOIN desk.booking USING (booking_id)
  WHERE booking.booking_status_type_id = $1
)
ORDER BY number ASC
-- [4] → 11 rows
SELECT number
FROM ops.room
WHERE room_id NOT IN (
  SELECT room_assignment.room_id
  FROM desk.room_assignment
  JOIN desk.booking USING (booking_id)
  WHERE booking.booking_status_type_id = $1
)
ORDER BY number ASC
-- [5] → 6 rows
(
  SELECT number
  FROM ops.room
  WHERE max_weight_kg >= $1
)
UNION
(
  SELECT number
  FROM ops.room
  WHERE floor = $2
)
ORDER BY number ASC
-- [6] → 1 row
(
  SELECT number
  FROM ops.room
  WHERE max_weight_kg >= $1
)
INTERSECT
(
  SELECT number
  FROM ops.room
  WHERE floor = $2
)
ORDER BY number ASC

-- flush · 1 RTT
-- [1] → 1 row
(
  SELECT number
  FROM ops.room
  WHERE max_weight_kg >= $1
)
INTERSECT ALL
(
  SELECT number
  FROM ops.room
  WHERE floor = $2
)
ORDER BY number ASC

-- flush · 1 RTT
-- [1] → 2 rows
(
  SELECT number
  FROM ops.room
  WHERE max_weight_kg >= $1
)
EXCEPT ALL
(
  SELECT number
  FROM ops.room
  WHERE floor = $2
)
ORDER BY number ASC

-- flush · 1 RTT
-- [1] → 1 row
SELECT bool_and(out_of_service IS FALSE) AS all_in_service, bool_or(max_weight_kg >= $1) AS has_heavy_duty, min(max_weight_kg) AS min_kg, max(max_weight_kg) AS max_kg, avg(max_weight_kg) AS avg_kg
FROM ops.room
-- [2] → 12 rows
SELECT number, max_weight_kg, rank() OVER (ORDER BY max_weight_kg DESC) AS wt_rank, first_value(number) OVER (ORDER BY max_weight_kg DESC, number ASC ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS heaviest_room, last_value(number) OVER (ORDER BY max_weight_kg DESC, number ASC ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS lightest_room
FROM ops.room
ORDER BY max_weight_kg DESC, number ASC
