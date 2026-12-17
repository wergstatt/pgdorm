-- pgdorm wire transcript · example `cookbook_composite_fk_subtypes`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 8

-- flush 1 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO desk.concierge_entry (dormitory_id, concierge_entry_type_id, summary)
VALUES ($1, $2, $3)
RETURNING concierge_entry_id, dormitory_id, concierge_entry_type_id, summary
-- [3] → 1 row
INSERT INTO desk.incident_detail (concierge_entry_id, severity, notes)
VALUES (currval(pg_get_serial_sequence('desk.concierge_entry', 'concierge_entry_id')), $1, $2)
RETURNING incident_detail_id, concierge_entry_id, concierge_entry_type_id, severity, notes
-- [4]
COMMIT

-- flush 2 · 1 RTT
-- [1] → 3 rows
WITH input AS (
  SELECT u.dormitory_id, u.concierge_entry_type_id, u.summary, u.vehicle_code, u.pickup_gate
  FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(dormitory_id, concierge_entry_type_id, summary, vehicle_code, pickup_gate, ord)
),
ins_parent AS (
  MERGE INTO desk.concierge_entry AS t
  USING input AS s
  ON FALSE
  WHEN NOT MATCHED THEN
    INSERT (dormitory_id, concierge_entry_type_id, summary)
    VALUES (s.dormitory_id, s.concierge_entry_type_id, s.summary)
  RETURNING t.concierge_entry_id, s.vehicle_code, s.pickup_gate
)
INSERT INTO desk.shuttle_detail (concierge_entry_id, vehicle_code, pickup_gate)
SELECT concierge_entry_id, vehicle_code, pickup_gate
FROM ins_parent
RETURNING shuttle_detail_id, concierge_entry_id, concierge_entry_type_id, vehicle_code, pickup_gate

-- flush 3 · 1 RTT
-- [1] → 4 rows
SELECT concierge_entry.concierge_entry_id, concierge_entry.dormitory_id, concierge_entry.concierge_entry_type_id, concierge_entry.summary, incident_detail.incident_detail_id, incident_detail.concierge_entry_id, incident_detail.concierge_entry_type_id, incident_detail.severity, incident_detail.notes, shuttle_detail.shuttle_detail_id, shuttle_detail.concierge_entry_id, shuttle_detail.concierge_entry_type_id, shuttle_detail.vehicle_code, shuttle_detail.pickup_gate
FROM desk.concierge_entry
LEFT JOIN desk.incident_detail USING (concierge_entry_id, concierge_entry_type_id)
LEFT JOIN desk.shuttle_detail USING (concierge_entry_id, concierge_entry_type_id)
ORDER BY concierge_entry.concierge_entry_id ASC

-- flush 4 · 1 RTT · error 23503
-- [1]
INSERT INTO desk.incident_detail (concierge_entry_id, severity, notes)
VALUES ($1, $2, $3)

-- flush 5 · 1 RTT · error 23503
-- [1]
UPDATE desk.concierge_entry
SET concierge_entry_type_id = $1
WHERE concierge_entry_id = $2

-- flush 6 · 1 RTT · error 23505
-- [1]
INSERT INTO desk.incident_detail (concierge_entry_id, severity, notes)
VALUES ($1, $2, $3)

-- flush 7 · 1 RTT
-- [1] → 1 affected
DELETE FROM desk.concierge_entry
WHERE concierge_entry_id = $1

-- flush 8 · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM desk.incident_detail
