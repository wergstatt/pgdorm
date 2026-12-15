-- pgdorm wire transcript · example `web_api_and_telemetry`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 23

-- flush 1 · 1 RTT
-- [1] → 1 row
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.create_guest */

-- flush 2 · 1 RTT · error 23505
-- [1]
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.create_guest */

-- flush 3 · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */

-- flush 4 · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */

-- flush 5 · 1 RTT
-- [1]
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */

-- flush 6 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE public_id = $1

-- flush 7 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY guest_id ASC
/* op:api.list_guests_raw */

-- flush 8 · 1 RTT
-- [1] → 1 row
SELECT current_setting($1), current_setting($2), current_setting($3), current_setting($4)

-- flush 9 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT $1
-- [3] → 1 row
SELECT $1
-- [4]
COMMIT

-- flush 10 · 1 RTT
-- [1] → 1 row
SELECT $1

-- flush 11 · 1 RTT
-- [1] → 1 row
SELECT $1

-- flush 12 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT current_setting($1, $2)

-- flush 13 · 1 RTT
-- [1]
COMMIT

-- flush 14 · 1 RTT
-- [1] → 1 row
SELECT uuidv7()

-- flush 15 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 16 · 1 RTT
-- [1] → 2 rows
SELECT extname, extversion
FROM pg_catalog.pg_extension
WHERE extname = ANY($1)

-- flush 17 · 1 RTT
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

-- flush 18 · 1 RTT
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

-- flush 19 · 1 RTT
-- [1] → 1 row
SELECT has_database_privilege(current_database(), $1)

-- flush 20 · 1 RTT
-- [1]
ROLLBACK

-- flush 21 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1

-- flush 22 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1

-- flush 23 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1
