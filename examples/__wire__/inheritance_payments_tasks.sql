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

-- flush 5 · 1 RTT
-- [1] → 1 row
WITH _pgdorm_cti_0 AS (
  INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO ops.maintenance_task (task_id, task_kind_type_id, requires_welder, parts_cost)
  SELECT task_id, task_kind_type_id, $6, $7
  FROM _pgdorm_cti_0
  RETURNING task_id, task_kind_type_id, requires_welder, parts_cost
)
SELECT _pgdorm_cti_1.task_id, _pgdorm_cti_1.task_kind_type_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.summary, _pgdorm_cti_0.claimed_by, _pgdorm_cti_0.done, _pgdorm_cti_1.requires_welder, _pgdorm_cti_1.parts_cost
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (task_id)

-- flush 6 · 1 RTT
-- [1] → 1 row
SELECT maintenance_task.task_id, maintenance_task.task_kind_type_id, task.room_id, task.summary, task.claimed_by, task.done, maintenance_task.requires_welder, maintenance_task.parts_cost
FROM ops.maintenance_task
JOIN ops.task USING (task_id)
WHERE maintenance_task.requires_welder IS TRUE
-- [2] → 2 rows
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done
FROM ops.task
ORDER BY task_id ASC

-- flush 7 · 1 RTT
-- [1] → 1 row
WITH _pgdorm_cti_0 AS (
  INSERT INTO ops.room_fixture (room_id, installed_on)
  VALUES ($1, $2)
  RETURNING room_fixture_id, room_id, installed_on
), _pgdorm_cti_1 AS (
  INSERT INTO ops.bath (room_fixture_id, capacity_liters)
  SELECT room_fixture_id, $3
  FROM _pgdorm_cti_0
  RETURNING room_fixture_id, capacity_liters
), _pgdorm_cti_2 AS (
  INSERT INTO ops.mud_bath (room_fixture_id, mud_temp_c)
  SELECT room_fixture_id, $4
  FROM _pgdorm_cti_1
  RETURNING room_fixture_id, mud_temp_c
)
SELECT _pgdorm_cti_2.room_fixture_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.installed_on, _pgdorm_cti_1.capacity_liters, _pgdorm_cti_2.mud_temp_c
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (room_fixture_id)
JOIN _pgdorm_cti_2 USING (room_fixture_id)

-- flush 8 · 1 RTT
-- [1] → 1 affected
INSERT INTO ops.trunk_shower (room_fixture_id, nozzle_count)
VALUES ($1, $2)

-- flush 9 · 1 RTT
-- [1] → 1 row
SELECT room.number, hot__bath.capacity_liters, hot.mud_temp_c
FROM ops.room
JOIN ops.room_fixture AS hot__room_fixture ON room.room_id = hot__room_fixture.room_id
JOIN ops.mud_bath AS hot ON hot__room_fixture.room_fixture_id = hot.room_fixture_id
JOIN ops.bath AS hot__bath ON hot.room_fixture_id = hot__bath.room_fixture_id
WHERE hot.mud_temp_c >= $1
-- [2] → 1 row
SELECT room_fixture.room_id
FROM ops.trunk_shower
JOIN ops.room_fixture USING (room_fixture_id)

-- flush 10 · 1 RTT
-- [1] → 1 affected
DELETE FROM ops.room_fixture
USING ops.mud_bath, ops.bath
WHERE bath.room_fixture_id = mud_bath.room_fixture_id AND room_fixture.room_fixture_id = mud_bath.room_fixture_id AND room_fixture.installed_on < $1

-- flush 11 · 1 RTT
-- [1]
SELECT room_fixture_id, room_id, installed_on
FROM ops.room_fixture
