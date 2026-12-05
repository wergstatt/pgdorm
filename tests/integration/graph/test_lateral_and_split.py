from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import Booking, Dormitory, Room
from tests.test_support.factories import DormSeededEnv


async def test_lateral_jsonb_60_field_chunking_and_limit(dorm_seeded: DormSeededEnv) -> None:
    sixty_fields: list[tuple[str, str]] = [
        ("number", "number"),
        *((f"k{i}", "number") for i in range(59)),
    ]
    q_lat = (
        pg.lateral_jsonb(
            Dormitory,
            Room,
            on=(Dormitory.dormitory_id, Room.dormitory_id),
            fields=sixty_fields,
            alias="rooms_json",
            parent_cols=(Dormitory.code,),
            child_order_by=(Room.number.asc(),),
        )
        .where(Dormitory.code.in_any(["LIS", "OPO"]))
        .order_by(Dormitory.dormitory_id.asc())
        .tag("graph.lateral_chunked_jsonb")
    )
    compiled_lat = dorm_seeded.pool.compile(q_lat)
    assert compiled_lat.sql.count("jsonb_build_object(") == 2
    assert " || " in compiled_lat.sql

    lat_rows: list[tuple[Any, ...]] = await dorm_seeded.pool.all(q_lat)
    assert len(lat_rows) == 2
    lis_code, lis_rooms = lat_rows[0]
    assert lis_code == "LIS"
    assert len(lis_rooms) == 8
    assert lis_rooms[0]["number"] == "101"
    assert lis_rooms[0]["k58"] == "101"

    # Bare Col field + limit + unfiltered direct SQL path
    lat_bare = (
        pg.lateral_jsonb(
            parent=Dormitory,
            child=Room,
            on=(Dormitory.dormitory_id, Room.dormitory_id),
            fields=[Room.number],
            alias="rooms",
            child_order_by=(Room.number.asc(),),
        )
        .order_by(Dormitory.dormitory_id.asc())
        .limit(1)
        .tag("graph.lat_unfiltered")
    )
    bare_rows = await dorm_seeded.pool.all(lat_bare)
    assert len(bare_rows) == 1
    assert isinstance(bare_rows[0][-1], list)
    assert len(bare_rows[0][-1]) == 8


async def test_split_load_two_rtts_dedup_empty_and_explain_helpers(
    dorm_seeded: DormSeededEnv,
    pg_db: TestDB,
) -> None:
    lis, opo, _mad = dorm_seeded.seed.dormitories
    rooms_rel = pg.SplitRelation(
        name="rooms",
        child_table=Room,
        child_fk=Room.dormitory_id,
        parent_key=Dormitory.dormitory_id,
        order_by=(Room.number.asc(),),
    )
    bookings_rel = pg.SplitRelation(
        name="bookings",
        child_table=Booking,
        child_fk=Booking.dormitory_id,
        parent_key=Dormitory.dormitory_id,
        order_by=(Booking.booking_id.asc(),),
    )

    async with dorm_seeded.pool.trace() as tr_split:
        split = await dorm_seeded.pool.split_load(
            pg.select(Dormitory)
            .where(Dormitory.code.in_any(["LIS", "OPO"]))
            .order_by(Dormitory.dormitory_id.asc())
            .tag("graph.split_dorms"),
            relations=(rooms_rel, bookings_rel),
            dedup=True,
        )
    assert tr_split.rtts == 2
    assert [d.code for d in split.parents] == ["LIS", "OPO"]
    assert len(split.for_parent(rooms_rel, lis.dormitory_id)) == 8
    assert [b.reference_code for b in split.for_parent(bookings_rel, opo.dormitory_id)] == [
        "DORM-OPO-001"
    ]

    # Filtered child relation + dedup=False + empty-parent short-circuit
    filtered_rel = pg.SplitRelation(
        name="floor1",
        child_table=Room,
        child_fk=Room.dormitory_id,
        parent_key=Dormitory.dormitory_id,
        where=Room.floor == 1,
    )
    f_split = await dorm_seeded.pool.split_load(
        pg.select(Dormitory).where(Dormitory.dormitory_id == lis.dormitory_id),
        relations=(filtered_rel,),
        dedup=False,
    )
    assert len(f_split.for_parent(filtered_rel, lis.dormitory_id)) == 4

    empty_split = await dorm_seeded.pool.split_load(
        pg.select(Dormitory).where(Dormitory.code == "NONE"),
        relations=(rooms_rel,),
    )
    assert empty_split.parents == ()
    assert empty_split.for_parent(rooms_rel, lis.dormitory_id) == []

    # QueryTrace.format_report() + ExplainPlan error / backward-scan / Delete structure checks
    async with dorm_seeded.pool.trace() as tr_rep:
        await dorm_seeded.pool.all(pg.select(Dormitory).order_by(Dormitory.dormitory_id.desc()))
    report_txt = tr_rep.format_report()
    assert "pgdorm Trace" in report_txt
    assert "Flush 1" in report_txt

    plan_desc = await dorm_seeded.pool.explain(
        pg.select(Dormitory).order_by(Dormitory.dormitory_id.desc()), disable_seqscan=True
    )
    assert plan_desc.total_cost >= 0.0
    assert len(plan_desc.node_types) >= 1
    assert "Backward" in plan_desc.format_structure()
    with pytest.raises(AssertionError, match="Expected index"):
        plan_desc.assert_uses_index("nonexistent_idx_xyz")

    plan_seq = await dorm_seeded.pool.explain(pg.select(Dormitory), disable_seqscan=False)
    with pytest.raises(AssertionError, match="Unexpected Seq Scan"):
        plan_seq.assert_no_seq_scan()

    # temp no-PK child dedup + Delete plan structure on isolated pg_db
    class GraphParent(pg.Table, schema="public"):
        graph_parent_id: pg.Col[int] = pg.pk(default=pg.identity())
        name: pg.Col[str] = pg.col()

    class GraphNote(pg.Table, schema="public"):
        graph_note_id: pg.Col[int] = pg.pk(default=pg.identity())
        graph_parent_id: pg.Col[int] = pg.fk(
            GraphParent.graph_parent_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )
        body: pg.Col[str] = pg.col()

    class _NoPkView:
        class GraphNote(pg.Table, read_only=True, schema="public"):
            graph_parent_id: pg.Col[int] = pg.fk(
                GraphParent.graph_parent_id, on_delete=pg.enums.OnDelete.NO_ACTION
            )
            body: pg.Col[str] = pg.col()

    NoPkNote = _NoPkView.GraphNote

    await pg_db.create_all(GraphParent, GraphNote)
    parent = await pg_db.one(
        pg.insert(GraphParent).values(GraphParent(name="P1")).returning(GraphParent)
    )
    await pg_db.execute(
        pg.insert(GraphNote).values(GraphNote(graph_parent_id=parent.graph_parent_id, body="hi"))
    )
    notes_rel = pg.SplitRelation(
        name="notes",
        child_table=NoPkNote,
        child_fk=NoPkNote.graph_parent_id,
        parent_key=GraphParent.graph_parent_id,
    )
    no_pk_split = await pg_db.split_load(
        pg.select(GraphParent).where(GraphParent.graph_parent_id == parent.graph_parent_id),
        relations=(notes_rel,),
        dedup=True,
    )
    assert [n.body for n in no_pk_split.for_parent(notes_rel, parent.graph_parent_id)] == ["hi"]

    plan_del = await pg_db.explain(
        pg.delete(GraphParent).where(GraphParent.graph_parent_id == -999), disable_seqscan=True
    )
    assert "(Delete)" in plan_del.format_structure()
