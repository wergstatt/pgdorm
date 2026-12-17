# Userland Graph Algorithms on `tx.iterate_keyed()` (Voronoi Shortest Paths & Barrier-Cut Components)

**Problem:** Standard `WITH RECURSIVE` CTEs are append-only — they cannot overwrite a node's best cost or union-find parent in place, so weighted shortest paths and connected components on cyclic graphs either blow up exponentially or force you to ship the entire graph into Python RAM.

With `tx.iterate_keyed()`, `pgdorm` gives you one general, PgBouncer-safe pure-SQL primitive (`USING KEY` keyed fixpoint recursion over a `pg_temp` table with `OnCommit.DROP`). Because `tx.iterate_keyed()` stays lean and general, you can build domain-specific graph algorithms **100% in userland** — zero core graph bloat, zero raw SQL, and constant prepared-plan shapes.

---

## Architecture at a glance

- **Zero graph primitives in core**: Every table (`SpEdge`, `SpState`, `SvBarrier`, `SvParent`, `SvHook`, `SvSnap`) is an ordinary `pg.Table(..., temp=True, on_commit=pg.enums.OnCommit.DROP)` declared right next to your domain code.
- **Multi-source Voronoi shortest paths**: Stage directed weighted edges once in 1 pipelined RTT, seed active pumps into `SpState`, and let `tx.iterate_keyed()` relax `DISTINCT ON (dst_id)` + `ON CONFLICT (node_id) DO UPDATE ... WHERE excluded.min_cost < SpState.min_cost` until `rows_affected == 0`.
- **Shiloach-Vishkin barrier-cut connected components**: Strip edges touching barrier nodes (such as `Manifold`s or `PressureReducer` inlets) from the union-find edge set, run Hook + Pointer-Jumping rounds inside `tx.iterate_keyed()` (`O(log V)` rounds), and classify radial branches, rings, internal cycles, meshes, and dry islands in 1 SQL query.
- **What-if valve shutoff simulation**: Filter out one `PipeValve` in the edge query and re-run the same userland solver inside a fresh transaction to verify how supply zones partition before closing a valve in production.

---

## 1. Multi-source weighted Voronoi shortest paths

Every active `WaterPump` seeds `SpState` with `min_cost=0, hops=0`. Each `tx.iterate_keyed()` round relaxes all outbound pipes, open valves, and active pressure reducers simultaneously and only updates a junction when a strictly shorter path is discovered:

<!-- dorm:code cookbook_graph_topology_and_paths#compute_voronoi_shortest_paths -->
```python title="examples/cookbook_graph_topology_and_paths.py · compute_voronoi_shortest_paths"
async def compute_voronoi_shortest_paths(pool: pg.Pool) -> None:
    # Multi-source weighted Voronoi shortest paths from active pumps via tx.iterate_keyed().
    async with pool.transaction() as tx:
        async with tx.pipeline() as pipe:
            pipe.stage(SpEdge, [], analyze=False)
            pipe.add(
                pg.insert(SpEdge).from_select(
                    pg.select(WaterPipe)
                    .where(WaterPipe.in_service)
                    .columns(
                        WaterPipe.from_pipe_junction_id,
                        WaterPipe.to_pipe_junction_id,
                        WaterPipe.length_m,
                    )
                )
            )
            pipe.add(
                pg.insert(SpEdge).from_select(
                    pg.select(WaterPipe)
                    .where(WaterPipe.in_service)
                    .columns(
                        WaterPipe.to_pipe_junction_id,
                        WaterPipe.from_pipe_junction_id,
                        WaterPipe.length_m,
                    )
                )
            )
            pipe.add(
                pg.insert(SpEdge).from_select(
                    pg.select(PipeValve)
                    .where(PipeValve.is_open)
                    .columns(
                        PipeValve.from_pipe_junction_id,
                        PipeValve.to_pipe_junction_id,
                        pg.lit(1),
                    )
                )
            )
            pipe.add(
                pg.insert(SpEdge).from_select(
                    pg.select(PipeValve)
                    .where(PipeValve.is_open)
                    .columns(
                        PipeValve.to_pipe_junction_id,
                        PipeValve.from_pipe_junction_id,
                        pg.lit(1),
                    )
                )
            )
            pipe.add(
                pg.insert(SpEdge).from_select(
                    pg.select(PressureReducer)
                    .where(PressureReducer.in_service)
                    .columns(
                        PressureReducer.inlet_pipe_junction_id,
                        PressureReducer.outlet_pipe_junction_id,
                        pg.lit(2),
                    )
                )
            )

        def relax_step(state: type[SpState]) -> pgt.InsertFromSelect[SpState]:
            cand_cost = state.min_cost + SpEdge.weight
            cand_hops = state.hops + pg.lit(1)
            return (
                pg.insert(state)
                .from_select(
                    pg.select(state)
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
                    )
                )
                .on_conflict_do_update(
                    state.node_id,
                    source_node_id=pg.excluded(state.source_node_id),
                    prev_node_id=pg.excluded(state.prev_node_id),
                    min_cost=pg.excluded(state.min_cost),
                    hops=pg.excluded(state.hops),
                    where=pg.excluded(state.min_cost) < state.min_cost,
                )
            )

        sp = await tx.iterate_keyed(
            SpState,
            seed=pg.select(WaterPump)
            .where(WaterPump.in_service)
            .columns(
                WaterPump.pipe_junction_id,
                WaterPump.pipe_junction_id,
                pg.cast(pg.lit(None), pg.BigInt),
                pg.lit(0),
                pg.lit(0),
            ),
            step=relax_step,
        )

        voronoi = await tx.all(
            pg.select(SpState)
            .join(WaterPump, on=WaterPump.pipe_junction_id == SpState.source_node_id)
            .group_by(WaterPump.name)
            .columns(
                WaterPump.name,
                pg.count().alias("junctions"),
                pg.max(SpState.min_cost).alias("furthest_m"),
            )
            .order_by(WaterPump.name.asc())
        )
        dry = await tx.all(
            pg.select(PipeJunction)
            .where(
                pg.not_exists(
                    pg.select(SpState).where(SpState.node_id == PipeJunction.pipe_junction_id)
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
```python title="examples/cookbook_graph_topology_and_paths.py · classify_manifold_branches"
async def classify_manifold_branches(pool: pg.Pool) -> None:
    # Cut the waterworks at every Manifold barrier and classify each branch in O(log V) rounds.
    async with pool.transaction() as tx:
        rounds, branches = await _solve_barrier_cut_sv(
            tx, barrier_select=pg.select(Manifold).columns(Manifold.pipe_junction_id)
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
```python title="examples/cookbook_graph_topology_and_paths.py · simulate_valve_shutoff_zones"
async def simulate_valve_shutoff_zones(pool: pg.Pool, seeded: SeededWaterworks) -> None:
    # Compare high-pressure pump supply zones before and after closing the V-TIE-NORTH tie valve.
    high_pressure_barriers = (
        pg.select(PressureReducer)
        .where(PressureReducer.in_service & (PressureReducer.inlet_bar >= 10))
        .columns(PressureReducer.inlet_pipe_junction_id)
    )
    async with pool.transaction() as tx:
        _, base = await _solve_barrier_cut_sv(
            tx, barrier_select=high_pressure_barriers, include_reducers=True
        )
    async with pool.transaction() as tx:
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

## What PostgreSQL actually received

<!-- dorm:wire cookbook_graph_topology_and_paths -->
<!-- /dorm:wire -->

<!-- dorm:nav -->
<!-- /dorm:nav -->
