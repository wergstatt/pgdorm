# Cookbook: Userland Voronoi shortest paths & barrier-cut components on tx.iterate_keyed().

import asyncio
from dataclasses import dataclass

import pgdorm as pg
import pgdorm.typing as pgt
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Dormitory

SCHEMA = "ex_cookbook_graph_topology_and_paths"


class PressureZoneType(pg.TypeTable, schema="ops"):
    MAIN_HIGH = 1
    WING_MEDIUM = 2
    ROOM_LOW = 3


class ValveKindType(pg.TypeTable, schema="ops"):
    ISOLATION = 1
    CHECK = 2
    MANIFOLD_COUPLER = 3


class PipeJunction(pg.Table, schema="ops"):
    pipe_junction_id: pg.Col[int] = pg.pk()
    dormitory_id: pg.Col[int | None] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.SET_NULL)
    pressure_zone_type_id: pg.Col[PressureZoneType] = pg.fk(
        PressureZoneType, on_delete=pg.enums.OnDelete.RESTRICT
    )
    code: pg.Col[str] = pg.col(unique=True)
    nominal_bar: pg.Col[int] = pg.col()


class WaterPump(pg.Table, schema="ops"):
    water_pump_id: pg.Col[int] = pg.pk()
    dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    pipe_junction_id: pg.Col[int] = pg.fk(
        PipeJunction, on_delete=pg.enums.OnDelete.RESTRICT, unique=True
    )
    name: pg.Col[str] = pg.col()
    in_service: pg.Col[bool] = pg.col(default=True)


class Manifold(pg.Table, schema="ops"):
    manifold_id: pg.Col[int] = pg.pk()
    dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    pipe_junction_id: pg.Col[int] = pg.fk(
        PipeJunction, on_delete=pg.enums.OnDelete.RESTRICT, unique=True
    )
    name: pg.Col[str] = pg.col()


class PressureReducer(pg.Table, schema="ops"):
    pressure_reducer_id: pg.Col[int] = pg.pk()
    dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    inlet_pipe_junction_id: pg.Col[int] = pg.fk(PipeJunction, on_delete=pg.enums.OnDelete.RESTRICT)
    outlet_pipe_junction_id: pg.Col[int] = pg.fk(PipeJunction, on_delete=pg.enums.OnDelete.RESTRICT)
    inlet_bar: pg.Col[int] = pg.col()
    outlet_bar: pg.Col[int] = pg.col()
    in_service: pg.Col[bool] = pg.col(default=True)
    name: pg.Col[str] = pg.col()


class PipeValve(pg.Table, schema="ops"):
    pipe_valve_id: pg.Col[int] = pg.pk()
    valve_kind_type_id: pg.Col[ValveKindType] = pg.fk(
        ValveKindType, on_delete=pg.enums.OnDelete.RESTRICT
    )
    from_pipe_junction_id: pg.Col[int] = pg.fk(PipeJunction, on_delete=pg.enums.OnDelete.RESTRICT)
    to_pipe_junction_id: pg.Col[int] = pg.fk(PipeJunction, on_delete=pg.enums.OnDelete.RESTRICT)
    is_open: pg.Col[bool] = pg.col(default=True)
    normal_closed: pg.Col[bool] = pg.col(default=False)
    name: pg.Col[str] = pg.col()


class WaterPipe(pg.Table, schema="ops"):
    water_pipe_id: pg.Col[int] = pg.pk()
    from_pipe_junction_id: pg.Col[int] = pg.fk(PipeJunction, on_delete=pg.enums.OnDelete.RESTRICT)
    to_pipe_junction_id: pg.Col[int] = pg.fk(PipeJunction, on_delete=pg.enums.OnDelete.RESTRICT)
    length_m: pg.Col[int] = pg.col()
    served_rooms: pg.Col[int] = pg.col(default=0)
    in_service: pg.Col[bool] = pg.col(default=True)
    name: pg.Col[str] = pg.col()


WATERWORKS_TABLES: tuple[pg.AnyTable, ...] = (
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
class SpEdge(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    src_id: pg.Col[int] = pg.col(index=True)
    dst_id: pg.Col[int] = pg.col()
    weight: pg.Col[int] = pg.col()


class SpState(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    node_id: pg.Col[int] = pg.pk()
    source_node_id: pg.Col[int] = pg.col(index=True)
    prev_node_id: pg.Col[int | None] = pg.col()
    min_cost: pg.Col[int] = pg.col()
    hops: pg.Col[int] = pg.col()


class SvBarrier(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    node_id: pg.Col[int] = pg.pk()


class SvRawEdge(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    edge_seq: pg.Col[int] = pg.pk()
    src_id: pg.Col[int] = pg.col()
    dst_id: pg.Col[int] = pg.col()
    served_rooms: pg.Col[int] = pg.col()


class SvPairEdge(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    edge_seq: pg.Col[int] = pg.pk()
    src_id: pg.Col[int] = pg.col()
    dst_id: pg.Col[int] = pg.col()


class SvParent(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    node_id: pg.Col[int] = pg.pk()
    parent_id: pg.Col[int] = pg.col()


class SvHook(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    target_id: pg.Col[int] = pg.pk()
    new_parent_id: pg.Col[int] = pg.col()


class SvSnap(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    node_id: pg.Col[int] = pg.pk()
    parent_id: pg.Col[int] = pg.col()


@dataclass(frozen=True, kw_only=True, slots=True)
class SeededWaterworks:
    dorm: Dormitory
    tie_valve_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class BranchSummary:
    kind: str
    barriers: int
    rooms: int


async def seed_waterworks(pool: pg.Pool, dorm: Dormitory) -> SeededWaterworks:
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
        pg.insert_many(
            PipeJunction,
            [
                PipeJunction(
                    dormitory_id=dorm_id,
                    pressure_zone_type_id=zone,
                    code=code,
                    nominal_bar=bar,
                )
                for code, dorm_id, zone, bar in junction_specs
            ],
        ).returning(PipeJunction)
    )
    j = {row.code: row.pipe_junction_id for row in inserted_j}

    await pool.execute(
        pg.insert_many(
            WaterPump,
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
        pg.insert_many(
            Manifold,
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
        pg.insert_many(
            PressureReducer,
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
        pg.insert_many(
            PipeValve,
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
        ).returning(PipeValve)
    )
    v_by_name = {v.name: v.pipe_valve_id for v in valves}

    await pool.execute(
        pg.insert_many(
            WaterPipe,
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


async def _solve_barrier_cut_sv(
    tx: pg.Transaction,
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
            pipe.stage(tbl, [], analyze=False)
        pipe.add(pg.insert(SvBarrier).from_select(barrier_select.distinct()))

        src_col = WaterPipe.from_pipe_junction_id.alias("src_id")
        dst_col = WaterPipe.to_pipe_junction_id.alias("dst_id")
        rooms_col = WaterPipe.served_rooms.alias("served_rooms")
        edge_union: pgt.SetOp[pgt.ResultRow] = pg.union_all(
            pg.select(WaterPipe).where(WaterPipe.in_service).columns(src_col, dst_col, rooms_col),
            pg.select(PipeValve)
            .where(valve_filter)
            .columns(
                PipeValve.from_pipe_junction_id.alias("src_id"),
                PipeValve.to_pipe_junction_id.alias("dst_id"),
                pg.lit(0).alias("served_rooms"),
            ),
        )
        if include_reducers:
            edge_union = pg.union_all(
                edge_union,
                pg.select(PressureReducer)
                .where(PressureReducer.in_service)
                .columns(
                    PressureReducer.inlet_pipe_junction_id.alias("src_id"),
                    PressureReducer.outlet_pipe_junction_id.alias("dst_id"),
                    pg.lit(0).alias("served_rooms"),
                ),
            )
        raw_cte = pg.cte("raw_edges", edge_union)
        seq = pg.row_number().over(
            order_by=[
                raw_cte[src_col].asc(),
                raw_cte[dst_col].asc(),
                raw_cte[rooms_col].asc(),
            ]
        )
        pipe.add(
            pg.insert(SvRawEdge).from_select(
                pg.with_(
                    raw_cte,
                    query=pg.select(raw_cte).columns(
                        seq,
                        raw_cte[src_col],
                        raw_cte[dst_col],
                        raw_cte[rooms_col],
                    ),
                )
            )
        )
        # Keep only non-barrier-to-non-barrier edges for union-find so components stop at barriers.
        src_is_b = pg.exists(pg.select(SvBarrier).where(SvBarrier.node_id == SvRawEdge.src_id))
        dst_is_b = pg.exists(pg.select(SvBarrier).where(SvBarrier.node_id == SvRawEdge.dst_id))
        pipe.add(
            pg.insert(SvPairEdge).from_select(
                pg.select(SvRawEdge)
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
            pg.delete(SvHook).allow_full_table(reason="reset SV hook buffer"),
            pg.insert(SvHook).from_select(
                pg.select(SvPairEdge)
                .join(pu, on=pu.node_id == SvPairEdge.src_id)
                .join(pv, on=pv.node_id == SvPairEdge.dst_id)
                .where(pu.parent_id != pv.parent_id)
                .group_by(pg.greatest(pu.parent_id, pv.parent_id))
                .columns(
                    pg.greatest(pu.parent_id, pv.parent_id),
                    pg.min(pg.least(pu.parent_id, pv.parent_id)),
                )
            ),
            pg.update(parent)
            .from_(SvHook)
            .set(parent_id=pg.least(parent.parent_id, SvHook.new_parent_id))
            .where(
                (parent.node_id == SvHook.target_id) & (SvHook.new_parent_id < parent.parent_id)
            ),
            pg.delete(SvSnap).allow_full_table(reason="reset SV pointer-jump snapshot"),
            pg.insert(SvSnap).from_select(
                pg.select(parent).columns(parent.node_id, parent.parent_id)
            ),
            pg.update(parent)
            .from_(SvSnap)
            .set(parent_id=SvSnap.parent_id)
            .where((parent.parent_id == SvSnap.node_id) & (SvSnap.parent_id != parent.parent_id)),
        )

    is_barrier_j = pg.exists(
        pg.select(SvBarrier).where(SvBarrier.node_id == PipeJunction.pipe_junction_id)
    )
    sv = await tx.iterate_keyed(
        SvParent,
        seed=pg.select(PipeJunction)
        .where(~is_barrier_j)
        .columns(PipeJunction.pipe_junction_id, PipeJunction.pipe_junction_id),
        step=sv_round,
    )

    pu = SvParent.alias("pu")
    pv = SvParent.alias("pv")
    bu = SvBarrier.alias("bu")
    bv = SvBarrier.alias("bv")
    comp_id = pg.coalesce(pu.parent_id, pv.parent_id).alias("comp_id")
    touch_barrier = pg.coalesce(bu.node_id, bv.node_id)
    async with tx.pipeline() as pipe:
        h_nodes = pipe.add(
            pg.select(SvParent).group_by(SvParent.parent_id).columns(SvParent.parent_id, pg.count())
        )
        h_edges = pipe.add(
            pg.select(SvRawEdge)
            .left_join(pu, on=pu.node_id == SvRawEdge.src_id)
            .left_join(pv, on=pv.node_id == SvRawEdge.dst_id)
            .left_join(bu, on=bu.node_id == SvRawEdge.src_id)
            .left_join(bv, on=bv.node_id == SvRawEdge.dst_id)
            .where(pu.parent_id.is_not_null() | pv.parent_id.is_not_null())
            .group_by(comp_id)
            .columns(
                comp_id,
                pg.count().filter(pu.parent_id.is_not_null() & pv.parent_id.is_not_null()),
                pg.count(touch_barrier),
                pg.count(touch_barrier, distinct=True),
                pg.coalesce(pg.sum(SvRawEdge.served_rooms), pg.lit(0)),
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


async def setup(pool: pg.Pool) -> SeededWaterworks:
    await pool.create_all(*ACT1_TABLES, *WATERWORKS_TABLES)
    lisbon, _, _ = await seed_lisbon_dorm(pool)
    return await seed_waterworks(pool, lisbon)


async def run(pool: pg.Pool, seeded: SeededWaterworks) -> None:
    await compute_voronoi_shortest_paths(pool)
    await classify_manifold_branches(pool)
    await simulate_valve_shutoff_zones(pool, seeded)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        seeded = await setup(pool)
        await run(pool, seeded)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
