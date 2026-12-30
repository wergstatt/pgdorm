-- pgdorm wire transcript · example `web_api_and_telemetry`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 12

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.create_guest */

-- flush · 1 RTT · error 23505
-- [1]
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.create_guest */

-- flush · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */

-- flush · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */

-- flush · 1 RTT
-- [1]
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */

-- flush · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE public_id = $1

-- flush · 1 RTT
-- [1] → 1 row
SELECT coalesce(json_agg(json_build_object('guest_id', _pgdorm_j.guest_id, 'public_id', _pgdorm_j.public_id, 'email', _pgdorm_j.email, 'first_name', _pgdorm_j.first_name, 'last_name', _pgdorm_j.last_name, 'full_name', _pgdorm_j.full_name, 'species_type_id', _pgdorm_j.species_type_id, 'phone', _pgdorm_j.phone, 'country', _pgdorm_j.country, 'birth_date', _pgdorm_j.birth_date, 'loyalty_tier_type_id', _pgdorm_j.loyalty_tier_type_id, 'peanut_points', _pgdorm_j.peanut_points, 'reinforced_floor', _pgdorm_j.reinforced_floor, 'extra_peanuts', _pgdorm_j.extra_peanuts, 'mud_bath_access', _pgdorm_j.mud_bath_access, 'pillow', _pgdorm_j.pillow, 'marketing_opt_in', _pgdorm_j.marketing_opt_in, 'created_at', CASE WHEN _pgdorm_j.created_at IS NULL THEN NULL WHEN NOT isfinite(_pgdorm_j.created_at) THEN (_pgdorm_j.created_at)::text WHEN date_trunc('second', _pgdorm_j.created_at) = _pgdorm_j.created_at THEN to_char(_pgdorm_j.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') ELSE to_char(_pgdorm_j.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END)), '[]'::json)
FROM (
  SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
  FROM desk.guest
  ORDER BY guest_id ASC
) AS _pgdorm_j
/* op:api.list_guests_raw */

-- flush · 1 RTT
-- [1] → 1 row
SELECT $1
-- [2] → 1 row
SELECT $1

-- flush · 1 RTT
-- [1] → 1 row
SELECT has_schema_privilege(CURRENT_SCHEMA, $1)

-- flush · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1

-- flush · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1

-- flush · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1
