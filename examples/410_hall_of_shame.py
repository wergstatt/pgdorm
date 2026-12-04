# The Zero-SQL Hall of Shame — 6 Live-Verified 1-RTT PostgreSQL Monster Exhibits.

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal

import pgdorm as pg
from pgdorm import Col
from schema import DATABASE_URL

SCHEMA = "ex_hall_of_shame"


class DormEvent(pg.Table):
    dorm_event_id: Col[int] = pg.pk(default=pg.identity())
    guest_name: Col[str] = pg.col()
    occurred_at: Col[datetime] = pg.col()


class StayCheckin(pg.Table):
    stay_checkin_id: Col[int] = pg.pk(default=pg.identity())
    guest_name: Col[str] = pg.col()
    stay_day: Col[date] = pg.col()


class WingNode(pg.Table):
    wing_node_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    parent_wing_node_id: Col[int | None] = pg.col(default=None)
    region_code: Col[str] = pg.col()
    tier: Col[str] = pg.col()
    beds: Col[int] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.parent_wing_node_id,),
                ref_cols=(cls.wing_node_id,),
                on_delete=pg.enums.OnDelete.SET_NULL,
            ),
        )


class ConciergeItem(pg.Table):
    concierge_item_id: Col[int] = pg.pk(default=pg.identity())
    wing_code: Col[str] = pg.col()
    title: Col[str] = pg.col()
    body: Col[str] = pg.col()
    fee: Col[Decimal] = pg.col()
    meta: Col[pg.Jsonb[pg.JsonObject]] = pg.col()


class DispatchJob(pg.Table):
    dispatch_job_id: Col[int] = pg.pk(default=pg.identity())
    wing_code: Col[str] = pg.col()
    state: Col[str] = pg.col()
    priority: Col[int] = pg.col()


class DispatchArchive(pg.Table):
    dispatch_archive_id: Col[int] = pg.pk(default=pg.identity())
    wing_code: Col[str] = pg.col()
    priority: Col[int] = pg.col()


async def exhibit_business_hours(pool: pg.Pool) -> None:
    local_ts = DormEvent.occurred_at.at_time_zone("Europe/Lisbon")
    isodow = pg.extract(pg.enums.ExtractField.ISODOW, local_ts)
    hour = pg.extract(pg.enums.ExtractField.HOUR, local_ts)
    bucket = (
        pg.case(
            (isodow.in_any([Decimal(6), Decimal(7)]), "weekend"),
            (hour.between(Decimal(9), Decimal(17)), "business"),
            else_="after_hours",
        )
    ).alias("bucket")

    async with pool.trace() as tr:
        rows = await pool.all(
            pg.select(DormEvent)
            .columns(DormEvent.guest_name, bucket)
            .order_by(DormEvent.dorm_event_id.asc())
        )
    assert tr.rtts == 1
    print(f"exhibit 1 ({tr.rtts} RTT): {rows}")
    # => exhibit 1 (1 RTT): [('Jumbo', 'business'), ('Pip', 'after_hours'), ('Tusk', 'weekend')]


async def exhibit_gap_and_island(pool: pg.Pool) -> None:
    prev_day = pg.lag(StayCheckin.stay_day).over(
        partition_by=[StayCheckin.guest_name],
        order_by=[StayCheckin.stay_day.asc()],
    )
    ordered = pg.cte(
        "ordered",
        pg.select(StayCheckin).columns(
            StayCheckin.guest_name,
            StayCheckin.stay_day,
            pg.case(
                (pg.cast(StayCheckin.stay_day - prev_day, "int4") == 1, 0),
                else_=1,
            ).alias("is_new"),
        ),
    )
    frame = pg.rows_between(
        pg.enums.FrameBoundKind.UNBOUNDED_PRECEDING, pg.enums.FrameBoundKind.CURRENT_ROW
    )
    islands = pg.cte(
        "islands",
        pg.select(ordered).columns(
            ordered.col("guest_name"),
            ordered.col("stay_day"),
            pg.sum(ordered.col("is_new"))
            .over(
                partition_by=[ordered.col("guest_name")],
                order_by=[ordered.col("stay_day").asc()],
                frame=frame,
            )
            .alias("island_id"),
        ),
    )
    async with pool.trace() as tr:
        streaks = await pool.all(
            pg.with_(
                ordered,
                islands,
                query=pg.select(islands)
                .columns(
                    islands.col("guest_name"),
                    pg.min(islands.col("stay_day")).alias("start_day"),
                    pg.max(islands.col("stay_day")).alias("end_day"),
                    pg.count().alias("nights"),
                )
                .group_by(islands.col("guest_name"), islands.col("island_id"))
                .having(pg.count() >= 2)
                .order_by(islands.col("guest_name").asc(), pg.min(islands.col("stay_day")).asc()),
            )
        )
    assert tr.rtts == 1
    print(f"exhibit 2 ({tr.rtts} RTT): {[(g, n) for g, _s, _e, n in streaks]}")
    # => exhibit 2 (1 RTT): [('Jumbo', 3), ('Pip', 2)]


async def exhibit_recursive_cube(pool: pg.Pool) -> None:
    tree = pg.recursive_cte(
        "wing_tree",
        base=pg.select(WingNode)
        .columns(
            WingNode.wing_node_id,
            WingNode.region_code,
            WingNode.tier,
            WingNode.beds,
        )
        .where(WingNode.parent_wing_node_id.is_null()),
        step=lambda ref: (
            pg.select(WingNode)
            .join_cte(ref, WingNode.parent_wing_node_id, ref.col("wing_node_id"))
            .columns(
                WingNode.wing_node_id,
                WingNode.region_code,
                WingNode.tier,
                WingNode.beds,
            )
        ),
        search=(pg.enums.SearchOrder.DEPTH, ["wing_node_id"], "depth_ord"),
        cycle=(["wing_node_id"], "is_cycle", "path"),
    )
    async with pool.trace() as tr:
        rollup_rows = await pool.all(
            pg.with_(
                tree,
                query=pg.select(tree)
                .columns(
                    tree.col("region_code"),
                    tree.col("tier"),
                    pg.grouping(tree.col("region_code"), tree.col("tier")).alias("grp_mask"),
                    pg.sum(tree.col("beds")).filter(tree.col("tier") == "vip").alias("vip_beds"),
                    pg.sum(tree.col("beds")).alias("total_beds"),
                )
                .where(tree.col("is_cycle") == False)  # noqa: E712
                .group_by(pg.rollup(tree.col("region_code"), tree.col("tier")))
                .order_by(
                    pg.grouping(tree.col("region_code"), tree.col("tier")).asc(),
                    tree.col("region_code").asc(),
                    tree.col("tier").asc(),
                ),
            )
        )
    assert tr.rtts == 1
    summary = [(t, m, str(tot)) for _r, t, m, _v, tot in rollup_rows]
    print(f"exhibit 3 ({tr.rtts} RTT): {summary}")
    # => exhibit 3 (1 RTT): [('std', 0, '12'), ('vip', 0, '12'), (None, 1, '24'), (None, 3, '24')]


async def exhibit_hybrid_fts_jsonpath(pool: pg.Pool) -> None:
    vec = pg.to_tsvector(ConciergeItem.body, config="english")
    q_ts = pg.websearch_to_tsquery("mud spa OR peanuts", config="english")
    vip_boost = pg.case(
        (pg.jsonb_path_exists(ConciergeItem.meta, "$.vip ? (@ == true)"), 2.0),
        else_=1.0,
    )
    blended = pg.greatest(pg.coalesce(pg.ts_rank_cd(vec, q_ts), 0.0) * vip_boost, 0.01)

    async with pool.trace() as tr:
        ranked = await pool.all(
            pg.select(ConciergeItem)
            .columns(ConciergeItem.title, blended.alias("score"))
            .where(
                pg.and_(
                    vec.ts_match(q_ts),
                    pg.jsonb_path_exists(ConciergeItem.meta, "$.wing.floor"),
                )
            )
            .order_by(blended.desc(), ConciergeItem.concierge_item_id.asc())
        )
    assert tr.rtts == 1
    print(f"exhibit 4 ({tr.rtts} RTT): {[t for t, _s in ranked]}")
    # => exhibit 4 (1 RTT): ['VIP Mud Spa', 'Garden Mud Bath', 'Peanut Platter']


async def exhibit_queue_claim_and_archive(pool: pg.Pool) -> None:
    # 1. Single-statement lock-free queue claim: FOR UPDATE SKIP LOCKED + UPDATE ... FROM.
    candidate = pg.cte(
        "candidate",
        pg.select(DispatchJob)
        .columns(DispatchJob.dispatch_job_id)
        .where(DispatchJob.state == "queued")
        .order_by(DispatchJob.priority.desc(), DispatchJob.dispatch_job_id.asc())
        .for_update(skip_locked=True)
        .limit(1),
    )
    async with pool.trace() as tr_claim:
        claimed = await pool.all(
            pg.with_(
                candidate,
                query=pg.update(DispatchJob)
                .from_(candidate)
                .set(state="claimed")
                .where(DispatchJob.dispatch_job_id == candidate.col("dispatch_job_id"))
                .returning(DispatchJob.wing_code, DispatchJob.state, DispatchJob.priority),
            )
        )
    assert tr_claim.rtts == 1

    # 2. Writable CTE atomic archive: DELETE ... USING ... RETURNING -> INSERT ... SELECT.
    purged = pg.cte(
        "purged",
        pg.delete(DispatchJob)
        .using(WingNode)
        .where(
            pg.and_(
                DispatchJob.wing_code == WingNode.code,
                DispatchJob.state == "done",
            )
        )
        .returning(DispatchJob.wing_code, DispatchJob.priority),
    )
    async with pool.trace() as tr_arch:
        archived = await pool.all(
            pg.with_(
                purged,
                query=pg.insert(DispatchArchive)
                .from_select(
                    pg.select(purged).columns(purged.col("wing_code"), purged.col("priority"))
                )
                .returning(DispatchArchive.wing_code, DispatchArchive.priority),
            )
        )
    assert tr_arch.rtts == 1
    print(f"exhibit 5 ({tr_claim.rtts}+{tr_arch.rtts} RTTs): claimed={claimed} archived={archived}")
    # => exhibit 5 (1+1 RTTs): claimed=[('EAST', 'claimed', 10)] archived=[('EAST', 3)]


async def exhibit_lateral_percentiles_jsonb(pool: pg.Pool) -> None:
    top_two = pg.lateral(
        pg.select(ConciergeItem)
        .columns(
            ConciergeItem.title,
            ConciergeItem.fee,
            ConciergeItem.meta.json_path_text("wing", "floor").alias("floor"),
        )
        .where(
            pg.and_(
                ConciergeItem.wing_code == WingNode.code,
                ConciergeItem.meta.json_has_all_keys(["vip", "wing"]),
            )
        )
        .order_by(ConciergeItem.fee.desc())
        .limit(2),
        alias="top_two",
    )
    async with pool.trace() as tr:
        rows = await pool.all(
            pg.select(WingNode)
            .join_lateral(top_two, kind=pg.enums.LateralJoinKind.LEFT)
            .columns(
                WingNode.code,
                pg.percentile_cont(0.95, order_by=top_two.col("fee", Decimal).asc()).alias(
                    "p95_fee"
                ),
                pg.string_agg(
                    top_two.col("floor", str),
                    ",",
                    order_by=[top_two.col("fee", Decimal).desc()],
                ).alias("floors"),
            )
            .where(WingNode.parent_wing_node_id.is_not_null())
            .group_by(WingNode.code)
            .order_by(WingNode.code.asc())
        )
    assert tr.rtts == 1
    print(f"exhibit 6 ({tr.rtts} RTT): {[(c, p95, fl) for c, p95, fl in rows]}")
    # => exhibit 6 (1 RTT): [('EAST', 174.0, 'penthouse,terrace'), ('WEST', 90.0, 'garden')]


async def seed_exhibits(pool: pg.Pool) -> None:
    events = [
        DormEvent(guest_name="Jumbo", occurred_at=datetime(2026, 6, 15, 10, 0, tzinfo=UTC)),
        DormEvent(guest_name="Pip", occurred_at=datetime(2026, 6, 15, 21, 0, tzinfo=UTC)),
        DormEvent(guest_name="Tusk", occurred_at=datetime(2026, 6, 14, 12, 0, tzinfo=UTC)),
    ]
    checkins = [
        StayCheckin(guest_name=g, stay_day=date(2026, 6, d))
        for g, d in [("Jumbo", 1), ("Jumbo", 2), ("Jumbo", 3), ("Jumbo", 6), ("Pip", 1), ("Pip", 2)]
    ]
    await pool.execute(pg.insert_many(DormEvent, events))
    await pool.execute(pg.insert_many(StayCheckin, checkins))
    (root,) = await pool.all(
        pg.insert_many(
            WingNode,
            [WingNode(code="HQ", parent_wing_node_id=None, region_code="EU", tier="std", beds=4)],
        ).returning(WingNode)
    )
    rid = root.wing_node_id
    await pool.execute(
        pg.insert_many(
            WingNode,
            [
                WingNode(
                    code="EAST", parent_wing_node_id=rid, region_code="EU", tier="vip", beds=12
                ),
                WingNode(
                    code="WEST", parent_wing_node_id=rid, region_code="EU", tier="std", beds=8
                ),
            ],
        )
    )
    items = [
        ConciergeItem(
            wing_code="EAST",
            title="VIP Mud Spa",
            body="Warm mud spa and roasted peanuts on arrival.",
            fee=Decimal("180.00"),
            meta={"vip": True, "wing": {"floor": "penthouse"}},
        ),
        ConciergeItem(
            wing_code="EAST",
            title="Peanut Platter",
            body="Fresh roasted peanuts for the evening lounge.",
            fee=Decimal("60.00"),
            meta={"vip": False, "wing": {"floor": "terrace"}},
        ),
        ConciergeItem(
            wing_code="WEST",
            title="Garden Mud Bath",
            body="Classic mud spa treatment in the garden wing.",
            fee=Decimal("90.00"),
            meta={"vip": True, "wing": {"floor": "garden"}},
        ),
    ]
    jobs = [
        DispatchJob(wing_code="EAST", state="queued", priority=10),
        DispatchJob(wing_code="WEST", state="queued", priority=5),
        DispatchJob(wing_code="EAST", state="done", priority=3),
    ]
    await pool.execute(pg.insert_many(ConciergeItem, items))
    await pool.execute(pg.insert_many(DispatchJob, jobs))


async def run(pool: pg.Pool) -> None:
    await pool.create_all(
        DormEvent,
        StayCheckin,
        WingNode,
        ConciergeItem,
        DispatchJob,
        DispatchArchive,
    )
    await seed_exhibits(pool)
    await exhibit_business_hours(pool)
    await exhibit_gap_and_island(pool)
    await exhibit_recursive_cube(pool)
    await exhibit_hybrid_fts_jsonpath(pool)
    await exhibit_queue_claim_and_archive(pool)
    await exhibit_lateral_percentiles_jsonb(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
