-- pgdorm wire transcript · example `cookbook_operational_doctor_and_types`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 7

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
INSERT INTO ops.door_gateway (dormitory_id, badge_code, mac_address)
VALUES ($1, $2, $3)
RETURNING door_gateway_id, dormitory_id, badge_code, mac_address

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO ops.room_availability (room_id, available_on, is_available)
VALUES ($1, $2, $3)
RETURNING room_availability_id, room_id, available_on, is_available

-- flush · 1 RTT
-- [1] → 1 row
SELECT room_availability_id, room_id, available_on, is_available
FROM ops.room_availability
WHERE room_availability_id = $1

-- flush · 1 RTT · error 23502
-- [1]
INSERT INTO ops.door_gateway (dormitory_id, badge_code, mac_address)
VALUES ($1, $2, $3)

-- flush · 1 RTT
-- [1] → 12 rows
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
ORDER BY room_id ASC
