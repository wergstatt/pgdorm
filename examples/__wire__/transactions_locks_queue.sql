-- pgdorm wire transcript · example `transactions_locks_queue`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 29

-- flush 1 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtextextended($1, $2))

-- flush 2 · 1 RTT
-- [1] → 1 affected
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2

-- flush 3 · 1 RTT
-- [1]
SAVEPOINT sp_1

-- flush 4 · 1 RTT
-- [1] → 1 affected
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2

-- flush 5 · 1 RTT
-- [1]
ROLLBACK TO SAVEPOINT sp_1
-- [2]
RELEASE SAVEPOINT sp_1

-- flush 6 · 1 RTT
-- [1]
COMMIT

-- flush 7 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
WHERE guest_id = $1

-- flush 8 · 1 RTT
-- [1]
BEGIN ISOLATION LEVEL SERIALIZABLE
-- [2] → 1 row
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2
RETURNING peanut_points

-- flush 9 · 1 RTT
-- [1]
COMMIT

-- flush 10 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
WITH _pgdorm_cti_0 AS (
  INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO ops.cleaning_task (task_id, task_kind_type_id, extra_towels, peanut_refill_kg)
  SELECT task_id, task_kind_type_id, $6, $7
  FROM _pgdorm_cti_0
  RETURNING task_id, task_kind_type_id, extra_towels, peanut_refill_kg
)
SELECT _pgdorm_cti_1.task_id, _pgdorm_cti_1.task_kind_type_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.summary, _pgdorm_cti_0.claimed_by, _pgdorm_cti_0.done, _pgdorm_cti_1.extra_towels, _pgdorm_cti_1.peanut_refill_kg
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (task_id)

-- flush 11 · 1 RTT
-- [1] → 1 row
WITH _pgdorm_cti_0 AS (
  INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO ops.cleaning_task (task_id, task_kind_type_id, extra_towels, peanut_refill_kg)
  SELECT task_id, task_kind_type_id, $6, $7
  FROM _pgdorm_cti_0
  RETURNING task_id, task_kind_type_id, extra_towels, peanut_refill_kg
)
SELECT _pgdorm_cti_1.task_id, _pgdorm_cti_1.task_kind_type_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.summary, _pgdorm_cti_0.claimed_by, _pgdorm_cti_0.done, _pgdorm_cti_1.extra_towels, _pgdorm_cti_1.peanut_refill_kg
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (task_id)

-- flush 12 · 1 RTT
-- [1] → 1 row
SELECT pg_notify($1, $2)

-- flush 13 · 1 RTT
-- [1]
COMMIT

-- flush 14 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_notify($1, $2)

-- flush 15 · 1 RTT
-- [1]
ROLLBACK

-- flush 16 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED

-- flush 17 · 1 RTT
-- [1] → 1 row
UPDATE ops.task
SET claimed_by = $1
WHERE task_id = $2
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done

-- flush 18 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED

-- flush 19 · 1 RTT
-- [1] → 1 row
UPDATE ops.task
SET claimed_by = $1
WHERE task_id = $2
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done

-- flush 20 · 1 RTT
-- [1]
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED

-- flush 21 · 1 RTT
-- [1]
COMMIT

-- flush 22 · 1 RTT
-- [1]
COMMIT

-- flush 23 · 1 RTT
-- [1] → 1 row
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3)
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush 24 · 1 RTT
-- [1] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1
-- [2] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1

-- flush 25 · 1 RTT
-- [1] → 1 row
UPDATE ops.front_desk_note
SET message = $1
WHERE xmin = $2 AND front_desk_note_id = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush 26 · 1 RTT
-- [1]
UPDATE ops.front_desk_note
SET message = $1
WHERE xmin = $2 AND front_desk_note_id = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush 27 · 1 RTT
-- [1] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1

-- flush 28 · 1 RTT
-- [1] → 1 row
UPDATE ops.front_desk_note
SET message = $1
WHERE xmin = $2 AND front_desk_note_id = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin

-- flush 29 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3)
-- [3]
LOCK TABLE desk.guest IN SHARE ROW EXCLUSIVE MODE
-- [4] → 1 row
SELECT peanut_points
FROM desk.guest
WHERE guest_id = $1
-- [5]
COMMIT
