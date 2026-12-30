# Userland Graph Algorithms on `tx.iterate_keyed()` (Voronoi Shortest Paths & Barrier-Cut Components)

**Problem:** Standard `WITH RECURSIVE` CTEs are append-only — they cannot overwrite a node's best cost or union-find parent in place, so weighted shortest paths and connected components on cyclic graphs either blow up exponentially or force you to ship the entire graph into Python RAM.

With `tx.iterate_keyed()`, `pgdorm` provides one general, PgBouncer-safe pure-SQL primitive (`USING KEY` keyed fixpoint recursion over a `pg_temp` table with `OnCommit.DROP`) so you can express domain-specific graph algorithms directly in typed Python with constant prepared-plan shapes.

---

## Architecture at a glance

- **Ordinary temporary tables**: Every table (`SpEdge`, `SpState`, `SvBarrier`, `SvParent`, `SvHook`, `SvSnap`) is a standard `pgd.Table(..., temp=pgd.enums.OnCommit.DROP)` declared next to your domain code.
- **Multi-source Voronoi shortest paths**: Stage directed weighted edges once in 1 pipelined RTT, seed active pumps into `SpState`, and let `tx.iterate_keyed()` relax `DISTINCT ON (dst_id)` + `ON CONFLICT (node_id) DO UPDATE ... WHERE excluded.min_cost < SpState.min_cost` until `rows_affected == 0`.
- **Shiloach-Vishkin barrier-cut connected components**: Strip edges touching barrier nodes (such as `Manifold`s or `PressureReducer` inlets) from the union-find edge set, run Hook + Pointer-Jumping rounds inside `tx.iterate_keyed()` (`O(log V)` rounds), and classify radial branches, rings, internal cycles, meshes, and dry islands in 1 SQL query.
- **What-if valve shutoff simulation**: Filter out one `PipeValve` in the edge query and re-run the same userland solver inside a fresh transaction to verify how supply zones partition before closing a valve in production.

> [!IMPORTANT]
> **Use `IsolationLevel.REPEATABLE_READ` for consistent multi-round snapshots:** Unlike a single-statement SQL `WITH RECURSIVE ... USING KEY` query, `tx.iterate_keyed()` executes each fixpoint round as its own SQL statement. Under PostgreSQL's default `READ COMMITTED` isolation, concurrent commits between rounds can become visible mid-traversal and mix two database states. Wrap `tx.iterate_keyed()` in `pool.transaction(pgd.TxOptions(isolation=pgd.enums.IsolationLevel.REPEATABLE_READ))` whenever all rounds must read a single consistent snapshot.

---

## 1. Multi-source weighted Voronoi shortest paths

Every active `WaterPump` seeds `SpState` with `min_cost=0, hops=0`. Each `tx.iterate_keyed()` round relaxes all outbound pipes, open valves, and active pressure reducers simultaneously and only updates a junction when a strictly shorter path is discovered:

<!-- dorm:code cookbook_graph_topology_and_paths#compute_voronoi_shortest_paths -->
```python title="examples/cookbook_graph_topology_and_paths.py · compute_voronoi_shortest_paths" hl_lines="158 161 162 164"
async def compute_voronoi_shortest_paths(pool: pgd.Pool) -> None:
    # Multi-source weighted Voronoi shortest paths from active pumps via tx.iterate_keyed().
    # REPEATABLE READ keeps every iterate_keyed() round on one consistent database snapshot.
    async with pool.transaction(
        pgd.TxOptions(isolation=pgd.enums.IsolationLevel.REPEATABLE_READ)
    ) as tx:
        async with tx.pipeline() as pipe:
            pipe.stage(SpEdge, [], pgd.StageOptions(analyze=False))
            sp_edge_cols = (SpEdge.src_id, SpEdge.dst_id, SpEdge.weight)
            pipe.add(
                pgd.insert(SpEdge).from_select(
                    pgd.select(WaterPipe)
                    .where(WaterPipe.in_service)
                    .columns(
                        WaterPipe.from_pipe_junction_id,
                        WaterPipe.to_pipe_junction_id,
                        WaterPipe.length_m,
                    ),
                    columns=sp_edge_cols,
                )
            )
            pipe.add(
                pgd.insert(SpEdge).from_select(
                    pgd.select(WaterPipe)
                    .where(WaterPipe.in_service)
                    .columns(
                        WaterPipe.to_pipe_junction_id,
                        WaterPipe.from_pipe_junction_id,
                        WaterPipe.length_m,
                    ),
                    columns=sp_edge_cols,
                )
            )
            pipe.add(
                pgd.insert(SpEdge).from_select(
                    pgd.select(PipeValve)
                    .where(PipeValve.is_open)
                    .columns(
                        PipeValve.from_pipe_junction_id,
                        PipeValve.to_pipe_junction_id,
                        pgd.lit(1),
                    ),
                    columns=sp_edge_cols,
                )
            )
            pipe.add(
                pgd.insert(SpEdge).from_select(
                    pgd.select(PipeValve)
                    .where(PipeValve.is_open)
                    .columns(
                        PipeValve.to_pipe_junction_id,
                        PipeValve.from_pipe_junction_id,
                        pgd.lit(1),
                    ),
                    columns=sp_edge_cols,
                )
            )
            pipe.add(
                pgd.insert(SpEdge).from_select(
                    pgd.select(PressureReducer)
                    .where(PressureReducer.in_service)
                    .columns(
                        PressureReducer.inlet_pipe_junction_id,
                        PressureReducer.outlet_pipe_junction_id,
                        pgd.lit(2),
                    ),
                    columns=sp_edge_cols,
                )
            )

        def relax_step(state: type[SpState]) -> pgt.InsertFromSelect[SpState]:
            cand_cost = state.min_cost + SpEdge.weight
            cand_hops = state.hops + pgd.lit(1)
            return (
                pgd.insert(state)
                .from_select(
                    pgd.select(state)
                    .join(SpEdge, on=SpEdge.src_id == state.node_id)
                    .distinct(SpEdge.dst_id)
                    .columns(
                        SpEdge.dst_id,
                        state.source_node_id,
                        state.node_id,
                        cand_cost,
                        cand_hops,
                    )
                    .order_by(
                        SpEdge.dst_id.asc(),
                        cand_cost.asc(),
                        cand_hops.asc(),
                        state.source_node_id.asc(),
                        state.node_id.asc(),
                    ),
                    columns=(
                        state.node_id,
                        state.source_node_id,
                        state.prev_node_id,
                        state.min_cost,
                        state.hops,
                    ),
                )
                .on_conflict_do_update(
                    state.node_id,
                    source_node_id=pgd.excluded(state.source_node_id),
                    prev_node_id=pgd.excluded(state.prev_node_id),
                    min_cost=pgd.excluded(state.min_cost),
                    hops=pgd.excluded(state.hops),
                    where=pgd.excluded(state.min_cost) < state.min_cost,
                )
            )

        sp = await tx.iterate_keyed(
            SpState,
            seed=pgd.insert(SpState).from_select(
                pgd.select(WaterPump)
                .where(WaterPump.in_service)
                .columns(
                    WaterPump.pipe_junction_id,
                    WaterPump.pipe_junction_id,
                    pgd.cast(pgd.lit(None), pgd.types.BigInt),
                    pgd.lit(0),
                    pgd.lit(0),
                ),
                columns=(
                    SpState.node_id,
                    SpState.source_node_id,
                    SpState.prev_node_id,
                    SpState.min_cost,
                    SpState.hops,
                ),
            ),
            step=relax_step,
        )

        voronoi = await tx.all(
            pgd.select(SpState)
            .join(WaterPump, on=WaterPump.pipe_junction_id == SpState.source_node_id)
            .group_by(WaterPump.name)
            .columns(
                WaterPump.name,
                pgd.fn.count().alias("junctions"),
                pgd.fn.max(SpState.min_cost).alias("furthest_m"),
            )
            .order_by(WaterPump.name.asc())
        )
        dry = await tx.all(
            pgd.select(PipeJunction)
            .where(
                pgd.not_exists(
                    pgd.select(SpState).where(SpState.node_id == PipeJunction.pipe_junction_id)
                )
            )
            .columns(PipeJunction.code)
            .order_by(PipeJunction.code.asc())
        )

    print(f"Voronoi shortest paths converged in {sp.rounds} rounds ({sp.row_count} reachable):")
    # => Voronoi shortest paths converged in 7 rounds (16 reachable):
    for pump_name, cnt, max_m in voronoi:
        print(f"  {pump_name}: {cnt} junctions (furthest={max_m}m)")
        # =>   North Tower Pump: 11 junctions (furthest=97m)
        # =>   South Tower Pump: 5 junctions (furthest=57m)
    print(f"  unreachable dry junctions: {[code for (code,) in dry]}")
    # =>   unreachable dry junctions: ['W-DRY-1', 'W-DRY-2']
```
<!-- /dorm:code -->

---

## 2. Barrier-cut connected components (Shiloach-Vishkin Hook + Pointer Jumping)

Cutting the graph at `Manifold` barriers keeps each branch isolated without leaking across manifold buses. Shiloach-Vishkin pointer jumping converges in **2 rounds** (`O(log V)`) regardless of chain length, then one grouped CTE classifies every branch:

<!-- dorm:code cookbook_graph_topology_and_paths#classify_manifold_branches -->
```python title="examples/cookbook_graph_topology_and_paths.py · classify_manifold_branches" hl_lines="10 13 14 15 16 17 18"
async def classify_manifold_branches(pool: pgd.Pool) -> None:
    # Cut the waterworks at every Manifold barrier and classify each branch in O(log V) rounds.
    async with pool.transaction(
        pgd.TxOptions(isolation=pgd.enums.IsolationLevel.REPEATABLE_READ)
    ) as tx:
        rounds, branches = await _solve_barrier_cut_sv(
            tx, barrier_select=pgd.select(Manifold).columns(Manifold.pipe_junction_id)
        )
    print(f"manifold branches={len(branches)} (sv_rounds={rounds}):")
    # => manifold branches=6 (sv_rounds=2):
    for b in branches:
        print(f"  {b.kind}: barriers={b.barriers} rooms={b.rooms}")
        # =>   inter-manifold-mesh: barriers=2 rooms=31
        # =>   inter-manifold-mesh: barriers=2 rooms=20
        # =>   internal-cycle: barriers=1 rooms=15
        # =>   radial: barriers=1 rooms=12
        # =>   radial: barriers=1 rooms=9
        # =>   dry-island: barriers=0 rooms=6
```
<!-- /dorm:code -->

---

## 3. What-if valve shutoff simulation

Reusing the same `_solve_barrier_cut_sv(...)` helper with high-pressure `PressureReducer` inlets as barriers simulates closing `V-TIE-NORTH` cleanly without modifying live database rows:

<!-- dorm:code cookbook_graph_topology_and_paths#simulate_valve_shutoff_zones -->
```python title="examples/cookbook_graph_topology_and_paths.py · simulate_valve_shutoff_zones" hl_lines="24 29"
async def simulate_valve_shutoff_zones(pool: pgd.Pool, seeded: SeededWaterworks) -> None:
    # Compare high-pressure pump supply zones before and after closing the V-TIE-NORTH tie valve.
    high_pressure_barriers = (
        pgd.select(PressureReducer)
        .where(PressureReducer.in_service & (PressureReducer.inlet_bar >= 10))
        .columns(PressureReducer.inlet_pipe_junction_id)
    )
    async with pool.transaction(
        pgd.TxOptions(isolation=pgd.enums.IsolationLevel.REPEATABLE_READ)
    ) as tx:
        _, base = await _solve_barrier_cut_sv(
            tx, barrier_select=high_pressure_barriers, include_reducers=True
        )
    async with pool.transaction(
        pgd.TxOptions(isolation=pgd.enums.IsolationLevel.REPEATABLE_READ)
    ) as tx:
        _, shutoff = await _solve_barrier_cut_sv(
            tx,
            barrier_select=high_pressure_barriers,
            shut_valve_id=seeded.tie_valve_id,
            include_reducers=True,
        )
    print("baseline supply zones:", [(z.kind, z.barriers, z.rooms) for z in base])
    # => baseline supply zones: [('inter-manifold-mesh', 2, 87), ('dry-island', 0, 6)]
    print(
        "after shutting V-TIE-NORTH:",
        [(z.kind, z.barriers, z.rooms) for z in shutoff if z.barriers > 0],
    )
    # => after shutting V-TIE-NORTH: [('internal-cycle', 1, 46), ('internal-cycle', 1, 41)]
```
<!-- /dorm:code -->

---

## Live wire transcript

<!-- dorm:wire cookbook_graph_topology_and_paths -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 126 statements in 34 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 7 statements pipelined ──
BEGIN ISOLATION LEVEL REPEATABLE READ;
CREATE TEMP TABLE IF NOT EXISTS sp_edge (
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,
  weight BIGINT NOT NULL
) ON COMMIT DROP;
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT from_pipe_junction_id, to_pipe_junction_id, length_m
FROM ops.water_pipe
WHERE in_service;
-- → 10 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT to_pipe_junction_id, from_pipe_junction_id, length_m
FROM ops.water_pipe
WHERE in_service;
-- → 10 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT from_pipe_junction_id, to_pipe_junction_id, $1
FROM ops.pipe_valve
WHERE is_open;
-- → 5 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT to_pipe_junction_id, from_pipe_junction_id, $1
FROM ops.pipe_valve
WHERE is_open;
-- → 5 affected
INSERT INTO pg_temp.sp_edge (src_id, dst_id, weight)
SELECT inlet_pipe_junction_id, outlet_pipe_junction_id, $1
FROM ops.pressure_reducer
WHERE in_service;
-- → 3 affected

-- ── round trip 2 · 4 statements pipelined ──
CREATE TEMP TABLE IF NOT EXISTS sp_state (
  node_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  source_node_id BIGINT NOT NULL,
  prev_node_id BIGINT,
  min_cost BIGINT NOT NULL,
  hops BIGINT NOT NULL,

  CONSTRAINT pk__sp_state__node_id__eczzop PRIMARY KEY (node_id)
) ON COMMIT DROP;
CREATE INDEX IF NOT EXISTS ix__sp_state__source_node_id__xzzzlc
  ON pg_temp.sp_state (source_node_id);
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT pipe_junction_id, pipe_junction_id, cast(NULL AS BIGINT), $1, $2
FROM ops.water_pump
WHERE in_service;
-- → 2 affected
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $1 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost;
-- → 2 affected

-- ── round trip 3 ──
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $1 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost;
-- → 5 affected

-- ── round trip 4 ──
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $1 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost;
-- → 5 affected

-- ── round trip 5 ──
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $1 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost;
-- → 1 affected

-- ── round trip 6 ──
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $1 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost;
-- → 1 affected

-- ── round trip 7 ──
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $1 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost;
-- → 1 affected

-- ── round trip 8 ──
INSERT INTO pg_temp.sp_state (node_id, source_node_id, prev_node_id, min_cost, hops)
SELECT DISTINCT ON (sp_edge.dst_id) sp_edge.dst_id, sp_state.source_node_id, sp_state.node_id, sp_state.min_cost + sp_edge.weight, sp_state.hops + $1
FROM pg_temp.sp_state
JOIN pg_temp.sp_edge ON sp_edge.src_id = sp_state.node_id
ORDER BY sp_edge.dst_id ASC, sp_state.min_cost + sp_edge.weight ASC, sp_state.hops + $1 ASC, sp_state.source_node_id ASC, sp_state.node_id ASC
ON CONFLICT (node_id) DO UPDATE SET
  source_node_id = EXCLUDED.source_node_id,
  prev_node_id = EXCLUDED.prev_node_id,
  min_cost = EXCLUDED.min_cost,
  hops = EXCLUDED.hops
WHERE sp_state.min_cost > EXCLUDED.min_cost;

-- ── round trip 9 ──
SELECT count(*)
FROM pg_temp.sp_state;
-- → 1 row

-- ── round trip 10 ──
SELECT water_pump.name, count(*) AS junctions, max(sp_state.min_cost) AS furthest_m
FROM pg_temp.sp_state
JOIN ops.water_pump ON water_pump.pipe_junction_id = sp_state.source_node_id
GROUP BY water_pump.name
ORDER BY water_pump.name ASC;
-- → 2 rows

-- ── round trip 11 ──
SELECT code
FROM ops.pipe_junction
WHERE NOT EXISTS (
  SELECT 1
  FROM pg_temp.sp_state
  WHERE sp_state.node_id = pipe_junction.pipe_junction_id
)
ORDER BY code ASC;
-- → 2 rows

-- ── round trip 12 ──
COMMIT;

-- ── round trip 13 · 9 statements pipelined ──
BEGIN ISOLATION LEVEL REPEATABLE READ;
CREATE TEMP TABLE IF NOT EXISTS sv_barrier (
  node_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,

  CONSTRAINT pk__sv_barrier__node_id__nrilmr PRIMARY KEY (node_id)
) ON COMMIT DROP;
CREATE TEMP TABLE IF NOT EXISTS sv_raw_edge (
  edge_seq BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,
  served_rooms BIGINT NOT NULL,

  CONSTRAINT pk__sv_raw_edge__edge_seq__zntlul PRIMARY KEY (edge_seq)
) ON COMMIT DROP;
CREATE TEMP TABLE IF NOT EXISTS sv_pair_edge (
  edge_seq BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  src_id BIGINT NOT NULL,
  dst_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_pair_edge__edge_seq__rjqxns PRIMARY KEY (edge_seq)
) ON COMMIT DROP;
CREATE TEMP TABLE IF NOT EXISTS sv_hook (
  target_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  new_parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_hook__target_id__ugzole PRIMARY KEY (target_id)
) ON COMMIT DROP;
CREATE TEMP TABLE IF NOT EXISTS sv_snap (
  node_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_snap__node_id__qtkwkk PRIMARY KEY (node_id)
) ON COMMIT DROP;
INSERT INTO pg_temp.sv_barrier (node_id)
SELECT DISTINCT pipe_junction_id
FROM ops.manifold;
-- → 4 affected
INSERT INTO pg_temp.sv_raw_edge (edge_seq, src_id, dst_id, served_rooms)
WITH raw_edges AS (
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, served_rooms AS served_rooms
  FROM ops.water_pipe
  WHERE in_service
  UNION ALL
  SELECT from_pipe_junction_id AS src_id, to_pipe_junction_id AS dst_id, $1 AS served_rooms
  FROM ops.pipe_valve
  WHERE is_open
)
SELECT row_number() OVER (ORDER BY src_id ASC, dst_id ASC, served_rooms ASC), src_id, dst_id, served_rooms
FROM raw_edges;
-- → 15 affected
INSERT INTO pg_temp.sv_pair_edge (edge_seq, src_id, dst_id)
SELECT edge_seq, src_id, dst_id
FROM pg_temp.sv_raw_edge
WHERE NOT EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = sv_raw_edge.src_id
) AND NOT EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = sv_raw_edge.dst_id
);
-- → 7 affected

-- ── round trip 14 · 8 statements pipelined ──
CREATE TEMP TABLE IF NOT EXISTS sv_parent (
  node_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  parent_id BIGINT NOT NULL,

  CONSTRAINT pk__sv_parent__node_id__psvpwc PRIMARY KEY (node_id)
) ON COMMIT DROP;
INSERT INTO pg_temp.sv_parent (node_id, parent_id)
SELECT pipe_junction_id, pipe_junction_id
FROM ops.pipe_junction
WHERE NOT EXISTS (
  SELECT 1
  FROM pg_temp.sv_barrier
  WHERE sv_barrier.node_id = pipe_junction.pipe_junction_id
);
-- → 14 affected
TRUNCATE TABLE pg_temp.sv_hook;
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id);
-- → 6 affected
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id;
-- → 6 affected
TRUNCATE TABLE pg_temp.sv_snap;
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent;
-- → 14 affected
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id;

-- ── round trip 15 · 6 statements pipelined ──
TRUNCATE TABLE pg_temp.sv_hook;
INSERT INTO pg_temp.sv_hook (target_id, new_parent_id)
SELECT greatest(pu.parent_id, pv.parent_id), min(least(pu.parent_id, pv.parent_id))
FROM pg_temp.sv_pair_edge
JOIN pg_temp.sv_parent AS pu ON pu.node_id = sv_pair_edge.src_id
JOIN pg_temp.sv_parent AS pv ON pv.node_id = sv_pair_edge.dst_id
WHERE pu.parent_id <> pv.parent_id
GROUP BY greatest(pu.parent_id, pv.parent_id);
UPDATE pg_temp.sv_parent
SET parent_id = least(sv_parent.parent_id, sv_hook.new_parent_id)
FROM pg_temp.sv_hook
WHERE sv_parent.node_id = sv_hook.target_id AND sv_hook.new_parent_id < sv_parent.parent_id;
TRUNCATE TABLE pg_temp.sv_snap;
INSERT INTO pg_temp.sv_snap (node_id, parent_id)
SELECT node_id, parent_id
FROM pg_temp.sv_parent;
-- → 14 affected
UPDATE pg_temp.sv_parent
SET parent_id = sv_snap.parent_id
FROM pg_temp.sv_snap
WHERE sv_parent.parent_id = sv_snap.node_id AND sv_snap.parent_id <> sv_parent.parent_id;

-- … 82 more statements in examples/__wire__/cookbook_graph_topology_and_paths.sql
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Composite-FK Subtypes](composite-fk-subtypes.md) | [Migration Recovery & DualPool →](migration-recovery-and-pgbouncer.md) |
<!-- /dorm:nav -->
