-- pgdorm wire transcript · example `cookbook_graph_topology_and_paths`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 34

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE IF NOT EXISTS sp_edge (
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,
  weight BIGINT NOT NULL
) ON COMMIT DROP
-- [3] → 10 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT from_pipe_junction_id, to_pipe_junction_id, length_m
FROM ops.water_pipe
WHERE in_service
-- [4] → 10 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT to_pipe_junction_id, from_pipe_junction_id, length_m
FROM ops.water_pipe
WHERE in_service
-- [5] → 5 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT from_pipe_junction_id, to_pipe_junction_id, $1
FROM ops.pipe_valve
WHERE is_open
-- [6] → 5 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT to_pipe_junction_id, from_pipe_junction_id, $1
FROM ops.pipe_valve
WHERE is_open
-- [7] → 3 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT inlet_pipe_junction_id, outlet_pipe_junction_id, $1
FROM ops.pressure_reducer
WHERE in_service

-- flush · 1 RTT
-- [1]
CREATE TEMP TABLE IF NOT EXISTS sp_state (
  node_id BIGINT NOT NULL,
  source_node_id BIGINT NOT NULL,
  prev_node_id BIGINT,
  min_cost BIGINT NOT NULL,
  hops BIGINT NOT NULL,

  CONSTRAINT pk__sp_state__node_id__eczzop PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [2]
CREATE INDEX IF NOT EXISTS ix__sp_state__source_node_id__xzzzlc
  ON pg_temp.sp_state (source_node_id)
-- [3] → 2 affected
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT pipe_junction_id, pipe_junction_id, cast(NULL AS BIGINT), $1, $2
FROM ops.water_pump
WHERE in_service
-- [4] → 2 affected
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $2 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost

-- flush · 1 RTT
-- [1] → 5 affected
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $2 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost

-- flush · 1 RTT
-- [1] → 5 affected
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $2 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost

-- flush · 1 RTT
-- [1] → 1 affected
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $2 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost

-- flush · 1 RTT
-- [1] → 1 affected
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $2 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost

-- flush · 1 RTT
-- [1] → 1 affected
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $2 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost

-- flush · 1 RTT
-- [1]
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $2 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost

-- flush · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM pg_temp.sp_state

-- flush · 1 RTT
-- [1] → 2 rows
SELECT water_pump.name, count(*) AS junctions, max(sp_state.min_cost) AS furthest_m
FROM pg_temp.sp_state
JOIN ops.water_pump ON water_pump.pipe_junction_id = sp_state.source_node_id
GROUP BY water_pump.name
ORDER BY water_pump.name ASC

-- flush · 1 RTT
-- [1] → 2 rows
SELECT code
FROM ops.pipe_junction
WHERE NOT EXISTS (
  SELECT 1
  FROM pg_temp.sp_state
  WHERE sp_state.node_id = pipe_junction.pipe_junction_id
)
ORDER BY code ASC

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE IF NOT EXISTS sv_barrier (
  node_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_barrier__node_id__nrilmr PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE IF NOT EXISTS sv_raw_edge (
  edge_seq BIGINT NOT NULL,
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,
  served_rooms BIGINT NOT NULL,

  CONSTRAINT pk__sv_raw_edge__edge_seq__zntlul PRIMARY KEY (edge_seq)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE IF NOT EXISTS sv_pair_edge (
  edge_seq BIGINT NOT NULL,
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_pair_edge__edge_seq__rjqxns PRIMARY KEY (edge_seq)
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE IF NOT EXISTS sv_hook (
  target_id BIGINT NOT NULL,
  new_parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_hook__target_id__ugzole PRIMARY KEY (target_id)
) ON COMMIT DROP
-- [6]
CREATE TEMP TABLE IF NOT EXISTS sv_snap (
  node_id BIGINT NOT NULL,
  parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_snap__node_id__qtkwkk PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [7] → 4 affected
INSERT INTO pg_temp.sv_barrier (node_id)
SELECT DISTINCT pipe_junction_id
FROM ops.manifold
-- [8] → 15 affected
WITH raw_edges AS (
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, served_rooms AS served_rooms
  FROM ops.water_pipe
  WHERE in_service
  UNION ALL
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, $1 AS served_rooms
  FROM ops.pipe_valve
  WHERE is_open
)
INSERT INTO pg_temp.sv_raw_edge (edge_seq, src_id, dst_id, served_rooms)
WITH raw_edges AS (
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, served_rooms AS served_rooms
  FROM ops.water_pipe
  WHERE in_service
  UNION ALL
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, $2 AS served_rooms
  FROM ops.pipe_valve
  WHERE is_open
)
SELECT row_number() OVER (ORDER BY src_id ASC, dst_id ASC, served_rooms ASC), src_id, dst_id, served_rooms
FROM raw_edges
-- [9] → 7 affected
INSERT INTO pg_temp.sv_pair_edge (edge_seq, src_id, dst_id)
SELECT edge_seq, src_id, dst_id
FROM pg_temp.sv_raw_edge
WHERE NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = sv_raw_edge.src_id
)) AND NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = sv_raw_edge.dst_id
))

-- flush · 1 RTT
-- [1]
CREATE TEMP TABLE IF NOT EXISTS sv_parent (
  node_id BIGINT NOT NULL,
  parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_parent__node_id__psvpwc PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [2] → 14 affected
INSERT INTO pg_temp.sv_parent (node_id, parent_id)
SELECT pipe_junction_id, pipe_junction_id
FROM ops.pipe_junction
WHERE NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = pipe_junction.pipe_junction_id
))
-- [3]
TRUNCATE TABLE pg_temp.sv_hook
-- [4] → 6 affected
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [5] → 6 affected
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [6]
TRUNCATE TABLE pg_temp.sv_snap
-- [7] → 14 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [8]
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1]
TRUNCATE TABLE pg_temp.sv_hook
-- [2]
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [3]
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [4]
TRUNCATE TABLE pg_temp.sv_snap
-- [5] → 14 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [6]
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM pg_temp.sv_parent

-- flush · 1 RTT
-- [1] → 8 rows
SELECT parent_id, count(*)
FROM pg_temp.sv_parent
GROUP BY parent_id
-- [2] → 6 rows
SELECT coalesce(pu.parent_id, pv.parent_id) AS comp_id, count(*) FILTER (WHERE pu.parent_id IS NOT NULL AND pv.parent_id IS NOT NULL), count(coalesce(bu.node_id, bv.node_id)), count(DISTINCT coalesce(bu.node_id, bv.node_id)), coalesce(sum(sv_raw_edge.served_rooms), $1)
FROM pg_temp.sv_raw_edge
LEFT JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_raw_edge.src_id
LEFT JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_raw_edge.dst_id
LEFT JOIN pg_temp.sv_barrier AS bu ON bu.node_id = sv_raw_edge.src_id
LEFT JOIN pg_temp.sv_barrier AS bv ON bv.node_id = sv_raw_edge.dst_id
WHERE pu.parent_id IS NOT NULL OR pv.parent_id IS NOT NULL
GROUP BY coalesce(pu.parent_id, pv.parent_id)

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE IF NOT EXISTS sv_barrier (
  node_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_barrier__node_id__nrilmr PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE IF NOT EXISTS sv_raw_edge (
  edge_seq BIGINT NOT NULL,
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,
  served_rooms BIGINT NOT NULL,

  CONSTRAINT pk__sv_raw_edge__edge_seq__zntlul PRIMARY KEY (edge_seq)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE IF NOT EXISTS sv_pair_edge (
  edge_seq BIGINT NOT NULL,
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_pair_edge__edge_seq__rjqxns PRIMARY KEY (edge_seq)
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE IF NOT EXISTS sv_hook (
  target_id BIGINT NOT NULL,
  new_parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_hook__target_id__ugzole PRIMARY KEY (target_id)
) ON COMMIT DROP
-- [6]
CREATE TEMP TABLE IF NOT EXISTS sv_snap (
  node_id BIGINT NOT NULL,
  parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_snap__node_id__qtkwkk PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [7] → 2 affected
INSERT INTO pg_temp.sv_barrier (node_id)
SELECT DISTINCT inlet_pipe_junction_id
FROM ops.pressure_reducer
WHERE in_service AND inlet_bar >= $1
-- [8] → 18 affected
WITH raw_edges AS (
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, served_rooms AS served_rooms
  FROM ops.water_pipe
  WHERE in_service
  UNION ALL
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, $1 AS served_rooms
  FROM ops.pipe_valve
  WHERE is_open
  UNION ALL
  SELECT inlet_pipe_junction_id AS src_id, outlet_pipe_junction_id AS dst_id, $2 AS served_rooms
  FROM ops.pressure_reducer
  WHERE in_service
)
INSERT INTO pg_temp.sv_raw_edge (edge_seq, src_id, dst_id, served_rooms)
WITH raw_edges AS (
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, served_rooms AS served_rooms
  FROM ops.water_pipe
  WHERE in_service
  UNION ALL
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, $3 AS served_rooms
  FROM ops.pipe_valve
  WHERE is_open
  UNION ALL
  SELECT inlet_pipe_junction_id AS src_id, outlet_pipe_junction_id AS dst_id, $4 AS served_rooms
  FROM ops.pressure_reducer
  WHERE in_service
)
SELECT row_number() OVER (ORDER BY src_id ASC, dst_id ASC, served_rooms ASC), src_id, dst_id, served_rooms
FROM raw_edges
-- [9] → 16 affected
INSERT INTO pg_temp.sv_pair_edge (edge_seq, src_id, dst_id)
SELECT edge_seq, src_id, dst_id
FROM pg_temp.sv_raw_edge
WHERE NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = sv_raw_edge.src_id
)) AND NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = sv_raw_edge.dst_id
))

-- flush · 1 RTT
-- [1]
CREATE TEMP TABLE IF NOT EXISTS sv_parent (
  node_id BIGINT NOT NULL,
  parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_parent__node_id__psvpwc PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [2] → 16 affected
INSERT INTO pg_temp.sv_parent (node_id, parent_id)
SELECT pipe_junction_id, pipe_junction_id
FROM ops.pipe_junction
WHERE NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = pipe_junction.pipe_junction_id
))
-- [3]
TRUNCATE TABLE pg_temp.sv_hook
-- [4] → 13 affected
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [5] → 13 affected
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [6]
TRUNCATE TABLE pg_temp.sv_snap
-- [7] → 16 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [8] → 8 affected
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1]
TRUNCATE TABLE pg_temp.sv_hook
-- [2] → 4 affected
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [3] → 1 affected
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [4]
TRUNCATE TABLE pg_temp.sv_snap
-- [5] → 16 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [6] → 6 affected
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1]
TRUNCATE TABLE pg_temp.sv_hook
-- [2] → 1 affected
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [3]
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [4]
TRUNCATE TABLE pg_temp.sv_snap
-- [5] → 16 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [6] → 1 affected
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1]
TRUNCATE TABLE pg_temp.sv_hook
-- [2]
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [3]
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [4]
TRUNCATE TABLE pg_temp.sv_snap
-- [5] → 16 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [6]
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM pg_temp.sv_parent

-- flush · 1 RTT
-- [1] → 2 rows
SELECT parent_id, count(*)
FROM pg_temp.sv_parent
GROUP BY parent_id
-- [2] → 2 rows
SELECT coalesce(pu.parent_id, pv.parent_id) AS comp_id, count(*) FILTER (WHERE pu.parent_id IS NOT NULL AND pv.parent_id IS NOT NULL), count(coalesce(bu.node_id, bv.node_id)), count(DISTINCT coalesce(bu.node_id, bv.node_id)), coalesce(sum(sv_raw_edge.served_rooms), $1)
FROM pg_temp.sv_raw_edge
LEFT JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_raw_edge.src_id
LEFT JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_raw_edge.dst_id
LEFT JOIN pg_temp.sv_barrier AS bu ON bu.node_id = sv_raw_edge.src_id
LEFT JOIN pg_temp.sv_barrier AS bv ON bv.node_id = sv_raw_edge.dst_id
WHERE pu.parent_id IS NOT NULL OR pv.parent_id IS NOT NULL
GROUP BY coalesce(pu.parent_id, pv.parent_id)

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE IF NOT EXISTS sv_barrier (
  node_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_barrier__node_id__nrilmr PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE IF NOT EXISTS sv_raw_edge (
  edge_seq BIGINT NOT NULL,
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,
  served_rooms BIGINT NOT NULL,

  CONSTRAINT pk__sv_raw_edge__edge_seq__zntlul PRIMARY KEY (edge_seq)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE IF NOT EXISTS sv_pair_edge (
  edge_seq BIGINT NOT NULL,
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_pair_edge__edge_seq__rjqxns PRIMARY KEY (edge_seq)
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE IF NOT EXISTS sv_hook (
  target_id BIGINT NOT NULL,
  new_parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_hook__target_id__ugzole PRIMARY KEY (target_id)
) ON COMMIT DROP
-- [6]
CREATE TEMP TABLE IF NOT EXISTS sv_snap (
  node_id BIGINT NOT NULL,
  parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_snap__node_id__qtkwkk PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [7] → 2 affected
INSERT INTO pg_temp.sv_barrier (node_id)
SELECT DISTINCT inlet_pipe_junction_id
FROM ops.pressure_reducer
WHERE in_service AND inlet_bar >= $1
-- [8] → 17 affected
WITH raw_edges AS (
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, served_rooms AS served_rooms
  FROM ops.water_pipe
  WHERE in_service
  UNION ALL
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, $1 AS served_rooms
  FROM ops.pipe_valve
  WHERE is_open AND pipe_valve_id <> $2
  UNION ALL
  SELECT inlet_pipe_junction_id AS src_id, outlet_pipe_junction_id AS dst_id, $3 AS served_rooms
  FROM ops.pressure_reducer
  WHERE in_service
)
INSERT INTO pg_temp.sv_raw_edge (edge_seq, src_id, dst_id, served_rooms)
WITH raw_edges AS (
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, served_rooms AS served_rooms
  FROM ops.water_pipe
  WHERE in_service
  UNION ALL
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, $4 AS served_rooms
  FROM ops.pipe_valve
  WHERE is_open AND pipe_valve_id <> $5
  UNION ALL
  SELECT inlet_pipe_junction_id AS src_id, outlet_pipe_junction_id AS dst_id, $6 AS served_rooms
  FROM ops.pressure_reducer
  WHERE in_service
)
SELECT row_number() OVER (ORDER BY src_id ASC, dst_id ASC, served_rooms ASC), src_id, dst_id, served_rooms
FROM raw_edges
-- [9] → 15 affected
INSERT INTO pg_temp.sv_pair_edge (edge_seq, src_id, dst_id)
SELECT edge_seq, src_id, dst_id
FROM pg_temp.sv_raw_edge
WHERE NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = sv_raw_edge.src_id
)) AND NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = sv_raw_edge.dst_id
))

-- flush · 1 RTT
-- [1]
CREATE TEMP TABLE IF NOT EXISTS sv_parent (
  node_id BIGINT NOT NULL,
  parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_parent__node_id__psvpwc PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [2] → 16 affected
INSERT INTO pg_temp.sv_parent (node_id, parent_id)
SELECT pipe_junction_id, pipe_junction_id
FROM ops.pipe_junction
WHERE NOT (EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = pipe_junction.pipe_junction_id
))
-- [3]
TRUNCATE TABLE pg_temp.sv_hook
-- [4] → 13 affected
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [5] → 13 affected
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [6]
TRUNCATE TABLE pg_temp.sv_snap
-- [7] → 16 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [8] → 7 affected
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1]
TRUNCATE TABLE pg_temp.sv_hook
-- [2] → 3 affected
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [3]
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [4]
TRUNCATE TABLE pg_temp.sv_snap
-- [5] → 16 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [6] → 3 affected
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1]
TRUNCATE TABLE pg_temp.sv_hook
-- [2] → 1 affected
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [3]
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [4]
TRUNCATE TABLE pg_temp.sv_snap
-- [5] → 16 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [6] → 1 affected
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1]
TRUNCATE TABLE pg_temp.sv_hook
-- [2]
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id)
-- [3]
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id
-- [4]
TRUNCATE TABLE pg_temp.sv_snap
-- [5] → 16 affected
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent
-- [6]
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id

-- flush · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM pg_temp.sv_parent

-- flush · 1 RTT
-- [1] → 3 rows
SELECT parent_id, count(*)
FROM pg_temp.sv_parent
GROUP BY parent_id
-- [2] → 3 rows
SELECT coalesce(pu.parent_id, pv.parent_id) AS comp_id, count(*) FILTER (WHERE pu.parent_id IS NOT NULL AND pv.parent_id IS NOT NULL), count(coalesce(bu.node_id, bv.node_id)), count(DISTINCT coalesce(bu.node_id, bv.node_id)), coalesce(sum(sv_raw_edge.served_rooms), $1)
FROM pg_temp.sv_raw_edge
LEFT JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_raw_edge.src_id
LEFT JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_raw_edge.dst_id
LEFT JOIN pg_temp.sv_barrier AS bu ON bu.node_id = sv_raw_edge.src_id
LEFT JOIN pg_temp.sv_barrier AS bv ON bv.node_id = sv_raw_edge.dst_id
WHERE pu.parent_id IS NOT NULL OR pv.parent_id IS NOT NULL
GROUP BY coalesce(pu.parent_id, pv.parent_id)

-- flush · 1 RTT
-- [1]
COMMIT
