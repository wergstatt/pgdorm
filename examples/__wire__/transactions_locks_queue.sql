-- pgdorm wire transcript · example `transactions_locks_queue`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 30

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtextextended($1, $2))

-- flush · 1 RTT
-- [1] → 1 affected
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2

-- flush · 1 RTT
-- [1]
SAVEPOINT sp_1

-- flush · 1 RTT
-- [1] → 1 affected
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2

-- flush · 1 RTT
-- [1]
ROLLBACK TO SAVEPOINT sp_1
-- [2]
RELEASE SAVEPOINT sp_1

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE guest_id = $1

-- flush · 1 RTT
-- [1]
BEGIN ISOLATION LEVEL SERIALIZABLE
-- [2] → 1 row
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2
RETURNING peanut_points

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg)
VALUES ($1, $2, $3, $4, $5, $6, $7)
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg)
VALUES ($1, $2, $3, $4, $5, $6, $7)
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg

-- flush · 1 RTT
-- [1] → 1 row
SELECT pg_notify($1, $2)

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_notify($1, $2)

-- flush · 1 RTT
-- [1]
ROLLBACK

-- flush · 1 RTT
-- [1] → 1 row
SELECT pg_notify($1, $2)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED

-- flush · 1 RTT
-- [1] → 1 row
UPDATE ops.task
SET claimed_by = $1
WHERE task_id = $2
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED

-- flush · 1 RTT
-- [1] → 1 row
UPDATE ops.task
SET claimed_by = $1
WHERE task_id = $2
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost

-- flush · 1 RTT
-- [1]
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3)
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush · 1 RTT
-- [1] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1
-- [2] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1

-- flush · 1 RTT
-- [1] → 1 row
UPDATE ops.front_desk_note
SET message = $1
WHERE front_desk_note_id = $2 AND xmin = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush · 1 RTT
-- [1]
UPDATE ops.front_desk_note
SET message = $1
WHERE front_desk_note_id = $2 AND xmin = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush · 1 RTT
-- [1] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1

-- flush · 1 RTT
-- [1] → 1 row
UPDATE ops.front_desk_note
SET message = $1
WHERE front_desk_note_id = $2 AND xmin = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3)
-- [3]
LOCK TABLE desk.guest IN SHARE ROW EXCLUSIVE MODE
-- [4] → 1 row
SELECT peanut_points, xmax, ctid
FROM desk.guest
WHERE guest_id = $1
-- [5]
COMMIT
