-- pgdorm wire transcript · example `multitenancy_rls`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 14

-- flush 1 · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 affected
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3)
-- [4]
COMMIT

-- flush 2 · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 affected
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3)

-- flush 3 · 1 RTT
-- [1]
COMMIT

-- flush 4 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note

-- flush 5 · 1 RTT
-- [1]
COMMIT

-- flush 6 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note

-- flush 7 · 1 RTT
-- [1]
COMMIT

-- flush 8 · 1 RTT · error 42501
-- [1]
BEGIN
-- [2]
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3]
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3)

-- flush 9 · 1 RTT
-- [1]
ROLLBACK

-- flush 10 · 1 RTT
-- [1] → 2 rows
INSERT INTO desk.rate_plan (dormitory_id, name)
SELECT u.c0, u.c1
FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord)
ORDER BY u.ord
RETURNING rate_plan_id, dormitory_id, name
-- [2] → 1 row
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush 11 · 1 RTT
-- [1] → 1 row
INSERT INTO desk.stay_quote (dormitory_id, guest_id, rate_plan_id, nightly_price)
VALUES ($1, $2, $3, $4)
RETURNING stay_quote_id, dormitory_id, guest_id, rate_plan_id, nightly_price

-- flush 12 · 1 RTT · error 23503
-- [1]
INSERT INTO desk.stay_quote (dormitory_id, guest_id, rate_plan_id, nightly_price)
VALUES ($1, $2, $3, $4)

-- flush 13 · 1 RTT
-- [1] → 1 affected
DELETE FROM desk.rate_plan
WHERE rate_plan_id = $1

-- flush 14 · 1 RTT
-- [1] → 1 row
SELECT stay_quote_id, dormitory_id, guest_id, rate_plan_id, nightly_price
FROM desk.stay_quote
WHERE stay_quote_id = $1
