-- pgdorm wire transcript · example `inheritance_payments_tasks`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 11

-- flush 1 · 1 RTT
-- [1] → 1 row
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at

-- flush 2 · 1 RTT
-- [1] → 1 affected
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, card_last4)
VALUES ($1, $2, $3, $4)
-- [2] → 1 affected
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, iban)
VALUES ($1, $2, $3, $4)
-- [3] → 1 affected
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, voucher_code)
VALUES ($1, $2, $3, $4)

-- flush 3 · 1 RTT
-- [1] → 3 rows
SELECT payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4, iban, voucher_code
FROM desk.payment
ORDER BY payment_id ASC
-- [2] → 1 row
SELECT payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4
FROM desk.payment
WHERE payment_method_type_id = $1
-- [3] → 3 rows
SELECT payment_method_type.code, payment.amount
FROM desk.payment
JOIN core.payment_method_type USING (payment_method_type_id)
ORDER BY payment.payment_id ASC

-- flush 4 · 1 RTT
-- [1] → 1 row
INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg)
VALUES ($1, $2, $3, $4, $5, $6, $7)
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg
-- [2] → 1 row
INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done, requires_welder, parts_cost)
VALUES ($1, $2, $3, $4, $5, $6, $7)
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, requires_welder, parts_cost

-- flush 5 · 1 RTT
-- [1] → 1 row
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done, requires_welder, parts_cost
FROM ops.task
WHERE task_kind_type_id = $1 AND requires_welder IS TRUE
-- [2] → 2 rows
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost
FROM ops.task
ORDER BY task_id ASC

-- flush 6 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO ops.room_fixture (room_id, installed_on)
VALUES ($1, $2)
RETURNING room_fixture_id, room_id, installed_on

-- flush 7 · 1 RTT
-- [1] → 1 row
INSERT INTO ops.bath (room_fixture_id, capacity_liters)
VALUES ($1, $2)
RETURNING bath_id, room_fixture_id, capacity_liters

-- flush 8 · 1 RTT
-- [1] → 1 affected
INSERT INTO ops.mud_bath (bath_id, mud_temp_c)
VALUES ($1, $2)
-- [2] → 1 affected
INSERT INTO ops.trunk_shower (room_fixture_id, nozzle_count)
VALUES ($1, $2)
-- [3]
COMMIT

-- flush 9 · 1 RTT
-- [1] → 1 row
SELECT room.number, bath.capacity_liters, mud_bath.mud_temp_c
FROM ops.room
JOIN ops.room_fixture USING (room_id)
JOIN ops.bath USING (room_fixture_id)
JOIN ops.mud_bath USING (bath_id)
WHERE mud_bath.mud_temp_c >= $1
-- [2] → 1 row
SELECT room_fixture.room_id
FROM ops.trunk_shower
JOIN ops.room_fixture USING (room_fixture_id)

-- flush 10 · 1 RTT
-- [1] → 1 affected
DELETE FROM ops.room_fixture
WHERE installed_on < $1

-- flush 11 · 1 RTT
-- [1]
SELECT room_fixture_id, room_id, installed_on
FROM ops.room_fixture
