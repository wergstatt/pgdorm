# Cookbook: Userland Voronoi shortest paths & barrier-cut components on tx.iterate_keyed().

import asyncio
from dataclasses import dataclass

import pgdorm as pgd
import pgdorm.typing as pgt
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Dormitory

SCHEMA = "ex_cookbook_graph_topology_and_paths"


class PressureZoneType(pgd.TypeTable, schema="ops"):
    MAIN_HIGH = 1
    WING_MEDIUM = 2
    ROOM_LOW = 3


class ValveKindType(pgd.TypeTable, schema="ops"):
    ISOLATION = 1
    CHECK = 2
    MANIFOLD_COUPLER = 3


class PipeJunction(pgd.Table, schema="ops"):
    pipe_junction_id: pgd.Col[int] = pgd.pk()
    dormitory_id: pgd.Col[int | None] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.SET_NULL)
    pressure_zone_type_id: pgd.Col[PressureZoneType] = pgd.fk(
        PressureZoneType, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    code: pgd.Col[str] = pgd.col(unique=True)
    nominal_bar: pgd.Col[int] = pgd.col()


class WaterPump(pgd.Table, schema="ops"):
    water_pump_id: pgd.Col[int] = pgd.pk()
    dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    pipe_junction_id: pgd.Col[int] = pgd.fk(
        PipeJunction, on_delete=pgd.enums.OnDelete.RESTRICT, unique=True
    )
    name: pgd.Col[str] = pgd.col()
    in_service: pgd.Col[bool] = pgd.col(default=True)


class Manifold(pgd.Table, schema="ops"):
    manifold_id: pgd.Col[int] = pgd.pk()
    dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    pipe_junction_id: pgd.Col[int] = pgd.fk(
        PipeJunction, on_delete=pgd.enums.OnDelete.RESTRICT, unique=True
    )
    name: pgd.Col[str] = pgd.col()


class PressureReducer(pgd.Table, schema="ops"):
    pressure_reducer_id: pgd.Col[int] = pgd.pk()
    dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    inlet_pipe_junction_id: pgd.Col[int] = pgd.fk(
        PipeJunction, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    outlet_pipe_junction_id: pgd.Col[int] = pgd.fk(
        PipeJunction, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    inlet_bar: pgd.Col[int] = pgd.col()
    outlet_bar: pgd.Col[int] = pgd.col()
    in_service: pgd.Col[bool] = pgd.col(default=True)
    name: pgd.Col[str] = pgd.col()


class PipeValve(pgd.Table, schema="ops"):
    pipe_valve_id: pgd.Col[int] = pgd.pk()
    valve_kind_type_id: pgd.Col[ValveKindType] = pgd.fk(
        ValveKindType, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    from_pipe_junction_id: pgd.Col[int] = pgd.fk(
        PipeJunction, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    to_pipe_junction_id: pgd.Col[int] = pgd.fk(PipeJunction, on_delete=pgd.enums.OnDelete.RESTRICT)
    is_open: pgd.Col[bool] = pgd.col(default=True)
    normal_closed: pgd.Col[bool] = pgd.col(default=False)
    name: pgd.Col[str] = pgd.col()


class WaterPipe(pgd.Table, schema="ops"):
    water_pipe_id: pgd.Col[int] = pgd.pk()
    from_pipe_junction_id: pgd.Col[int] = pgd.fk(
        PipeJunction, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    to_pipe_junction_id: pgd.Col[int] = pgd.fk(PipeJunction, on_delete=pgd.enums.OnDelete.RESTRICT)
    length_m: pgd.Col[int] = pgd.col()
    served_rooms: pgd.Col[int] = pgd.col(default=0)
    in_service: pgd.Col[bool] = pgd.col(default=True)
    name: pgd.Col[str] = pgd.col()


WATERWORKS_TABLES: tuple[pgd.AnyTable, ...] = (
    PressureZoneType,
    ValveKindType,
    PipeJunction,
    WaterPump,
    Manifold,
    PressureReducer,
    PipeValve,
    WaterPipe,
)


# Userland pg_temp tables (ON COMMIT DROP for full PoolMode.TRANSACTION / PgBouncer safety).
class SpEdge(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    src_id: pgd.Col[int] = pgd.col(index=True)
    dst_id: pgd.Col[int] = pgd.col()
    weight: pgd.Col[int] = pgd.col()


class SpState(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    node_id: pgd.Col[int] = pgd.pk()
    source_node_id: pgd.Col[int] = pgd.col(index=True)
    prev_node_id: pgd.Col[int | None] = pgd.col()
    min_cost: pgd.Col[int] = pgd.col()
    hops: pgd.Col[int] = pgd.col()


class SvBarrier(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    node_id: pgd.Col[int] = pgd.pk()


class SvRawEdge(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    edge_seq: pgd.Col[int] = pgd.pk()
    src_id: pgd.Col[int] = pgd.col()
    dst_id: pgd.Col[int] = pgd.col()
    served_rooms: pgd.Col[int] = pgd.col()


class SvPairEdge(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    edge_seq: pgd.Col[int] = pgd.pk()
    src_id: pgd.Col[int] = pgd.col()
    dst_id: pgd.Col[int] = pgd.col()


class SvParent(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    node_id: pgd.Col[int] = pgd.pk()
    parent_id: pgd.Col[int] = pgd.col()


class SvHook(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    target_id: pgd.Col[int] = pgd.pk()
    new_parent_id: pgd.Col[int] = pgd.col()


class SvSnap(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    node_id: pgd.Col[int] = pgd.pk()
    parent_id: pgd.Col[int] = pgd.col()


@dataclass(frozen=True, kw_only=True, slots=True)
class SeededWaterworks:
    dorm: Dormitory
    tie_valve_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class BranchSummary:
    kind: str
    barriers: int
    rooms: int


async def seed_waterworks(pool: pgd.Pool, dorm: Dormitory) -> SeededWaterworks:
    # Seed the Lisbon Elephant Dormitory's 18-junction 3-pressure campus waterworks.
    junction_specs: list[tuple[str, int | None, PressureZoneType, int]] = [
        ("PUMP-N", dorm.dormitory_id, PressureZoneType.MAIN_HIGH, 10),
        ("PUMP-S", dorm.dormitory_id, PressureZoneType.MAIN_HIGH, 10),
        ("MAN-N1", dorm.dormitory_id, PressureZoneType.WING_MEDIUM, 6),
        ("MAN-N2", dorm.dormitory_id, PressureZoneType.WING_MEDIUM, 6),
        ("MAN-S1", dorm.dormitory_id, PressureZoneType.WING_MEDIUM, 6),
        ("W-RAD-1", None, PressureZoneType.WING_MEDIUM, 6),
        ("W-RAD-2", None, PressureZoneType.WING_MEDIUM, 6),
        ("MAN-BATH", None, PressureZoneType.ROOM_LOW, 2),
        ("BATH-1", None, PressureZoneType.ROOM_LOW, 2),
        ("BATH-2", None, PressureZoneType.ROOM_LOW, 2),
        ("W-RING-1", None, PressureZoneType.WING_MEDIUM, 6),
        ("W-RING-2", None, PressureZoneType.WING_MEDIUM, 6),
        ("W-TIE-MID", None, PressureZoneType.WING_MEDIUM, 6),
        ("W-S1", None, PressureZoneType.WING_MEDIUM, 6),
        ("W-S2", None, PressureZoneType.WING_MEDIUM, 6),
        ("W-S3", None, PressureZoneType.WING_MEDIUM, 6),
        ("W-DRY-1", None, PressureZoneType.WING_MEDIUM, 6),
        ("W-DRY-2", None, PressureZoneType.WING_MEDIUM, 6),
    ]
    inserted_j = await pool.all(
        pgd.insert(PipeJunction)
        .values(
            [
                PipeJunction(
                    dormitory_id=dorm_id,
                    pressure_zone_type_id=zone,
                    code=code,
                    nominal_bar=bar,
                )
                for code, dorm_id, zone, bar in junction_specs
            ],
        )
        .returning(PipeJunction)
    )
    j = {row.code: row.pipe_junction_id for row in inserted_j}

    await pool.execute(
        pgd.insert(WaterPump).values(
            [
                WaterPump(
                    dormitory_id=dorm.dormitory_id,
                    pipe_junction_id=j["PUMP-N"],
                    name="North Tower Pump",
                ),
                WaterPump(
                    dormitory_id=dorm.dormitory_id,
                    pipe_junction_id=j["PUMP-S"],
                    name="South Tower Pump",
                ),
                WaterPump(
                    dormitory_id=dorm.dormitory_id,
                    pipe_junction_id=j["W-DRY-1"],
                    name="Reserve Maintenance Pump",
                    in_service=False,
                ),
            ],
        )
    )
    await pool.execute(
        pgd.insert(Manifold).values(
            [
                Manifold(
                    dormitory_id=dorm.dormitory_id,
                    pipe_junction_id=j["MAN-N1"],
                    name="North Wing Manifold A",
                ),
                Manifold(
                    dormitory_id=dorm.dormitory_id,
                    pipe_junction_id=j["MAN-N2"],
                    name="North Wing Manifold B",
                ),
                Manifold(
                    dormitory_id=dorm.dormitory_id,
                    pipe_junction_id=j["MAN-S1"],
                    name="South Wing Manifold",
                ),
                Manifold(
                    dormitory_id=dorm.dormitory_id,
                    pipe_junction_id=j["MAN-BATH"],
                    name="Mud-Bath Floor Manifold",
                ),
            ],
        )
    )
    await pool.execute(
        pgd.insert(PressureReducer).values(
            [
                PressureReducer(
                    dormitory_id=dorm.dormitory_id,
                    inlet_pipe_junction_id=j["PUMP-N"],
                    outlet_pipe_junction_id=j["MAN-N1"],
                    inlet_bar=10,
                    outlet_bar=6,
                    name="PR-NORTH-MAIN",
                ),
                PressureReducer(
                    dormitory_id=dorm.dormitory_id,
                    inlet_pipe_junction_id=j["PUMP-S"],
                    outlet_pipe_junction_id=j["MAN-S1"],
                    inlet_bar=10,
                    outlet_bar=6,
                    name="PR-SOUTH-MAIN",
                ),
                PressureReducer(
                    dormitory_id=dorm.dormitory_id,
                    inlet_pipe_junction_id=j["W-RAD-2"],
                    outlet_pipe_junction_id=j["MAN-BATH"],
                    inlet_bar=6,
                    outlet_bar=2,
                    name="PR-MUD-BATH",
                ),
                PressureReducer(
                    dormitory_id=dorm.dormitory_id,
                    inlet_pipe_junction_id=j["PUMP-S"],
                    outlet_pipe_junction_id=j["MAN-S1"],
                    inlet_bar=10,
                    outlet_bar=6,
                    in_service=False,
                    name="PR-SOUTH-SPARE",
                ),
            ],
        )
    )
    valves = await pool.all(
        pgd.insert(PipeValve)
        .values(
            [
                PipeValve(
                    valve_kind_type_id=ValveKindType.MANIFOLD_COUPLER,
                    from_pipe_junction_id=j["MAN-N1"],
                    to_pipe_junction_id=j["MAN-N2"],
                    is_open=True,
                    name="V-COUP-NORTH",
                ),
                PipeValve(
                    valve_kind_type_id=ValveKindType.ISOLATION,
                    from_pipe_junction_id=j["MAN-N1"],
                    to_pipe_junction_id=j["W-RAD-1"],
                    is_open=True,
                    name="V-RADIAL",
                ),
                PipeValve(
                    valve_kind_type_id=ValveKindType.ISOLATION,
                    from_pipe_junction_id=j["MAN-N1"],
                    to_pipe_junction_id=j["W-RING-1"],
                    is_open=True,
                    name="V-RING-A",
                ),
                PipeValve(
                    valve_kind_type_id=ValveKindType.ISOLATION,
                    from_pipe_junction_id=j["W-RING-2"],
                    to_pipe_junction_id=j["MAN-N2"],
                    is_open=True,
                    name="V-RING-B",
                ),
                PipeValve(
                    valve_kind_type_id=ValveKindType.ISOLATION,
                    from_pipe_junction_id=j["MAN-N2"],
                    to_pipe_junction_id=j["W-TIE-MID"],
                    is_open=True,
                    name="V-TIE-NORTH",
                ),
                PipeValve(
                    valve_kind_type_id=ValveKindType.ISOLATION,
                    from_pipe_junction_id=j["W-RAD-2"],
                    to_pipe_junction_id=j["W-DRY-1"],
                    is_open=False,
                    normal_closed=True,
                    name="V-MAINT-SHUTOFF",
                ),
                PipeValve(
                    valve_kind_type_id=ValveKindType.ISOLATION,
                    from_pipe_junction_id=j["W-S2"],
                    to_pipe_junction_id=j["W-RAD-2"],
                    is_open=False,
                    normal_closed=True,
                    name="V-WING-BYPASS",
                ),
            ],
        )
        .returning(PipeValve)
    )
    v_by_name = {v.name: v.pipe_valve_id for v in valves}

    await pool.execute(
        pgd.insert(WaterPipe).values(
            [
                WaterPipe(
                    from_pipe_junction_id=j["W-RAD-1"],
                    to_pipe_junction_id=j["W-RAD-2"],
                    length_m=60,
                    served_rooms=12,
                    name="P-RADIAL-WING",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["MAN-BATH"],
                    to_pipe_junction_id=j["BATH-1"],
                    length_m=18,
                    served_rooms=4,
                    name="P-BATH-1",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["BATH-1"],
                    to_pipe_junction_id=j["BATH-2"],
                    length_m=14,
                    served_rooms=5,
                    name="P-BATH-2",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["W-RING-1"],
                    to_pipe_junction_id=j["W-RING-2"],
                    length_m=45,
                    served_rooms=20,
                    name="P-RING-WING",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["W-TIE-MID"],
                    to_pipe_junction_id=j["MAN-S1"],
                    length_m=95,
                    served_rooms=31,
                    name="P-TIE-SOUTH",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["MAN-S1"],
                    to_pipe_junction_id=j["W-S1"],
                    length_m=30,
                    served_rooms=5,
                    name="P-SOUTH-FEED",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["W-S1"],
                    to_pipe_junction_id=j["W-S2"],
                    length_m=22,
                    served_rooms=4,
                    name="P-SOUTH-LOOP-1",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["W-S2"],
                    to_pipe_junction_id=j["W-S3"],
                    length_m=20,
                    served_rooms=3,
                    name="P-SOUTH-LOOP-2",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["W-S3"],
                    to_pipe_junction_id=j["W-S1"],
                    length_m=25,
                    served_rooms=3,
                    name="P-SOUTH-LOOP-3",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["W-DRY-1"],
                    to_pipe_junction_id=j["W-DRY-2"],
                    length_m=40,
                    served_rooms=6,
                    name="P-DRY-ISLAND",
                ),
                WaterPipe(
                    from_pipe_junction_id=j["W-RAD-2"],
                    to_pipe_junction_id=j["W-S2"],
                    length_m=35,
                    served_rooms=0,
                    in_service=False,
                    name="P-MAINT-BYPASS",
                ),
            ],
        )
    )
    return SeededWaterworks(dorm=dorm, tie_valve_id=v_by_name["V-TIE-NORTH"])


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


async def _solve_barrier_cut_sv(
    tx: pgd.Transaction,
    *,
    barrier_select: pgt.Select[pgt.ResultRow],
    shut_valve_id: int | None = None,
    include_reducers: bool = False,
) -> tuple[int, list[BranchSummary]]:
    # Reusable userland Shiloach-Vishkin barrier-cut connected-component solver on iterate_keyed().
    valve_filter = (
        PipeValve.is_open
        if shut_valve_id is None
        else PipeValve.is_open & (PipeValve.pipe_valve_id != shut_valve_id)
    )
    async with tx.pipeline() as pipe:
        for tbl in (SvBarrier, SvRawEdge, SvPairEdge, SvHook, SvSnap):
            pipe.stage(tbl, [], pgd.StageOptions(analyze=False))
        pipe.add(
            pgd.insert(SvBarrier).from_select(
                barrier_select.distinct(), columns=(SvBarrier.node_id,)
            )
        )

        src_col = WaterPipe.from_pipe_junction_id.alias("src_id")
        dst_col = WaterPipe.to_pipe_junction_id.alias("dst_id")
        rooms_col = WaterPipe.served_rooms.alias("served_rooms")
        edge_union: pgt.SetOp[pgt.ResultRow] = pgd.union_all(
            pgd.select(WaterPipe).where(WaterPipe.in_service).columns(src_col, dst_col, rooms_col),
            pgd.select(PipeValve)
            .where(valve_filter)
            .columns(
                PipeValve.from_pipe_junction_id.alias("src_id"),
                PipeValve.to_pipe_junction_id.alias("dst_id"),
                pgd.lit(0).alias("served_rooms"),
            ),
        )
        if include_reducers:
            edge_union = pgd.union_all(
                edge_union,
                pgd.select(PressureReducer)
                .where(PressureReducer.in_service)
                .columns(
                    PressureReducer.inlet_pipe_junction_id.alias("src_id"),
                    PressureReducer.outlet_pipe_junction_id.alias("dst_id"),
                    pgd.lit(0).alias("served_rooms"),
                ),
            )
        raw_cte = pgd.cte("raw_edges", edge_union)
        seq = pgd.fn.row_number().over(
            order_by=[
                raw_cte[src_col].asc(),
                raw_cte[dst_col].asc(),
                raw_cte[rooms_col].asc(),
            ]
        )
        pipe.add(
            pgd.insert(SvRawEdge).from_select(
                pgd.with_(
                    raw_cte,
                    query=pgd.select(raw_cte).columns(
                        seq,
                        raw_cte[src_col],
                        raw_cte[dst_col],
                        raw_cte[rooms_col],
                    ),
                ),
                columns=(
                    SvRawEdge.edge_seq,
                    SvRawEdge.src_id,
                    SvRawEdge.dst_id,
                    SvRawEdge.served_rooms,
                ),
            )
        )
        # Keep only non-barrier-to-non-barrier edges for union-find so components stop at barriers.
        src_is_b = pgd.exists(pgd.select(SvBarrier).where(SvBarrier.node_id == SvRawEdge.src_id))
        dst_is_b = pgd.exists(pgd.select(SvBarrier).where(SvBarrier.node_id == SvRawEdge.dst_id))
        pipe.add(
            pgd.insert(SvPairEdge).from_select(
                pgd.select(SvRawEdge)
                .where(~src_is_b & ~dst_is_b)
                .columns(SvRawEdge.edge_seq, SvRawEdge.src_id, SvRawEdge.dst_id)
            )
        )

    def sv_round(
        parent: type[SvParent],
    ) -> tuple[pgt.Executable[object], ...]:
        pu = parent.alias("pu")
        pv = parent.alias("pv")
        return (
            pgd.truncate(SvHook),
            pgd.insert(SvHook).from_select(
                pgd.select(SvPairEdge)
                .join(pu, on=pu.node_id == SvPairEdge.src_id)
                .join(pv, on=pv.node_id == SvPairEdge.dst_id)
                .where(pu.parent_id != pv.parent_id)
                .group_by(pgd.fn.greatest(pu.parent_id, pv.parent_id))
                .columns(
                    pgd.fn.greatest(pu.parent_id, pv.parent_id),
                    pgd.fn.min(pgd.fn.least(pu.parent_id, pv.parent_id)),
                ),
                columns=(SvHook.target_id, SvHook.new_parent_id),
            ),
            pgd.update(parent)
            .from_(SvHook)
            .set(parent_id=pgd.fn.least(parent.parent_id, SvHook.new_parent_id))
            .where(
                (parent.node_id == SvHook.target_id) & (SvHook.new_parent_id < parent.parent_id)
            ),
            pgd.truncate(SvSnap),
            pgd.insert(SvSnap).from_select(
                pgd.select(parent).columns(parent.node_id, parent.parent_id)
            ),
            pgd.update(parent)
            .from_(SvSnap)
            .set(parent_id=SvSnap.parent_id)
            .where((parent.parent_id == SvSnap.node_id) & (SvSnap.parent_id != parent.parent_id)),
        )

    is_barrier_j = pgd.exists(
        pgd.select(SvBarrier).where(SvBarrier.node_id == PipeJunction.pipe_junction_id)
    )
    sv = await tx.iterate_keyed(
        SvParent,
        seed=pgd.insert(SvParent).from_select(
            pgd.select(PipeJunction)
            .where(~is_barrier_j)
            .columns(PipeJunction.pipe_junction_id, PipeJunction.pipe_junction_id),
            columns=(SvParent.node_id, SvParent.parent_id),
        ),
        step=sv_round,
    )

    pu = SvParent.alias("pu")
    pv = SvParent.alias("pv")
    bu = SvBarrier.alias("bu")
    bv = SvBarrier.alias("bv")
    comp_id = pgd.fn.coalesce(pu.parent_id, pv.parent_id).alias("comp_id")
    touch_barrier = pgd.fn.coalesce(bu.node_id, bv.node_id)
    async with tx.pipeline() as pipe:
        h_nodes = pipe.add(
            pgd.select(SvParent)
            .group_by(SvParent.parent_id)
            .columns(SvParent.parent_id, pgd.fn.count())
        )
        h_edges = pipe.add(
            pgd.select(SvRawEdge)
            .left_join(pu, on=pu.node_id == SvRawEdge.src_id)
            .left_join(pv, on=pv.node_id == SvRawEdge.dst_id)
            .left_join(bu, on=bu.node_id == SvRawEdge.src_id)
            .left_join(bv, on=bv.node_id == SvRawEdge.dst_id)
            .where(pu.parent_id.is_not_null() | pv.parent_id.is_not_null())
            .group_by(comp_id)
            .columns(
                comp_id,
                pgd.fn.count().filter(pu.parent_id.is_not_null() & pv.parent_id.is_not_null()),
                pgd.fn.count(touch_barrier),
                pgd.fn.count(touch_barrier, distinct=True),
                pgd.fn.coalesce(pgd.fn.sum(SvRawEdge.served_rooms), pgd.lit(0)),
            )
        )
    node_counts = dict(h_nodes.all())
    summaries: list[BranchSummary] = []
    for cid, e_cnt, b_touches, b_cnt, rooms in h_edges.all():
        n_cnt = node_counts.get(cid, 0)
        kind = (
            "dry-island"
            if b_cnt == 0
            else "inter-manifold-mesh"
            if b_cnt >= 2
            else "internal-cycle"
            if e_cnt >= n_cnt
            else "manifold-ring"
            if b_touches >= 2
            else "radial"
        )
        summaries.append(BranchSummary(kind=kind, barriers=b_cnt, rooms=int(rooms)))
    summaries.sort(key=lambda s: (-s.rooms, -s.barriers, s.kind))
    return sv.rounds, summaries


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


async def setup(pool: pgd.Pool) -> SeededWaterworks:
    await pool.create_all(*ACT1_TABLES, *WATERWORKS_TABLES)
    lisbon, _, _ = await seed_lisbon_dorm(pool)
    return await seed_waterworks(pool, lisbon)


async def run(pool: pgd.Pool, seeded: SeededWaterworks) -> None:
    await compute_voronoi_shortest_paths(pool)
    await classify_manifold_branches(pool)
    await simulate_valve_shutoff_zones(pool, seeded)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        seeded = await setup(pool)
        await run(pool, seeded)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
