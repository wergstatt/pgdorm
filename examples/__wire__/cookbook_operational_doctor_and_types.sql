-- pgdorm wire transcript · example `cookbook_operational_doctor_and_types`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 18

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT current_setting($1), current_setting($2), current_setting($3), current_setting($4)

-- flush 2 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT $1
-- [3] → 1 row
SELECT $1
-- [4]
COMMIT

-- flush 3 · 1 RTT
-- [1] → 1 row
SELECT $1

-- flush 4 · 1 RTT
-- [1] → 1 row
SELECT $1

-- flush 5 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT current_setting($1, $2)

-- flush 6 · 1 RTT
-- [1]
COMMIT

-- flush 7 · 1 RTT
-- [1] → 1 row
SELECT uuidv7()

-- flush 8 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 9 · 1 RTT
-- [1] → 2 rows
SELECT extname, extversion
FROM pg_catalog.pg_extension
WHERE extname = ANY($1)

-- flush 10 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE IF NOT EXISTS pgdorm_doctor_stage (
  code TEXT NOT NULL,
  val BIGINT NOT NULL
) ON COMMIT DROP
-- [3] → 2 affected
INSERT INTO pg_temp.pgdorm_doctor_stage (code, val)
SELECT u.c0, u.c1
FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord)
ORDER BY u.ord

-- flush 11 · 1 RTT
-- [1] → 1 row
UPDATE pg_temp.pgdorm_doctor_stage
SET val = $1
WHERE code = $2
RETURNING OLD.val, NEW.val
-- [2]
UPDATE pg_temp.pgdorm_doctor_stage
SET val = $1
WHERE code = $2
RETURNING OLD.val, NEW.val

-- flush 12 · 1 RTT
-- [1] → 1 row
SELECT has_database_privilege(current_database(), $1)

-- flush 13 · 1 RTT
-- [1]
ROLLBACK

-- flush 14 · 1 RTT
-- [1] → 1 row
INSERT INTO ops.door_gateway (dormitory_id, badge_code, mac_address)
VALUES ($1, $2, $3)
RETURNING door_gateway_id, dormitory_id, badge_code, mac_address

-- flush 15 · 1 RTT
-- [1] → 1 row
INSERT INTO ops.room_availability (room_id, available_on, is_available)
VALUES ($1, $2, $3)
RETURNING room_availability_id, room_id, available_on, is_available

-- flush 16 · 1 RTT
-- [1] → 1 row
SELECT room_availability_id, room_id, available_on, is_available
FROM ops.room_availability
WHERE room_availability_id = $1

-- flush 17 · 1 RTT · error 23502
-- [1]
INSERT INTO ops.door_gateway (dormitory_id, badge_code, mac_address)
VALUES ($1, $2, $3)

-- flush 18 · 1 RTT
-- [1] → 12 rows
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
ORDER BY room_id ASC
