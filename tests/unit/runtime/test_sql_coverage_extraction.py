import importlib
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.query import Executable, PreparedQuery, lateral, prepare
from pgdorm.query._internal import (
    compile_statement,
    extract_coverage_cols,
    table_not_null_cols,
    table_range_cols,
)
from pgdorm.runtime import SqlCoverageConfig, SqlCoverageRecorder, inspect_coverage
from tests.test_support.dorm import (
    Booking,
    DoorEvent,
    Dormitory,
    Guest,
    MudBath,
    Region,
    Room,
    Species,
    StageGuestFeed,
    Task,
)


def _extract_nn(
    stmt: Executable[object] | PreparedQuery[object],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return extract_coverage_cols(stmt)[0]


pytestmark = pytest.mark.unit


def test_extract_not_null_cols_all_statement_shapes() -> None:
    guest_cols = table_not_null_cols(Guest)
    assert guest_cols[0] == "guest_id"
    assert "email" in guest_cols
    assert "phone" not in guest_cols

    r_alias = Room.alias("r")
    base_cte = pgd.cte("active_rooms", pgd.select(Room).where(Room.max_guests > 0))
    rec_cte = pgd.recursive_cte(
        "region_tree",
        pgd.select(Region),
        lambda r: pgd.select(Region).join_cte(r, Region.region_id, r[Region.region_id]),
    )
    wcte = pgd.cte("del_rooms", pgd.delete(Room).where(Room.room_id == 1).returning(Room.room_id))
    lat_sub = lateral(
        pgd.select(Booking).where(Booking.dormitory_id == Room.dormitory_id), alias="b"
    )
    sample_stage = StageGuestFeed(
        email="dumbo@dorm.example",
        first_name="Dumbo",
        last_name="Trunk",
        species_type_id=Species.SAVANNA,
    )
    reg_row = Region(code="eu", name="Europe")
    src_cols = (Guest.email, Guest.first_name, Guest.last_name, Guest.species_type_id)
    dst_cols = (
        StageGuestFeed.email,
        StageGuestFeed.first_name,
        StageGuestFeed.last_name,
        StageGuestFeed.species_type_id,
    )

    for stmt, expected in (
        (pgd.select(StageGuestFeed), {"stage_guest_feed"}),
        (
            pgd.select(r_alias)
            .join(Dormitory, on=(r_alias.dormitory_id == Dormitory.dormitory_id))
            .semi_join(Booking, on=(Booking.dormitory_id == r_alias.dormitory_id))
            .where(pgd.exists(pgd.select(Guest).where(Guest.guest_id == Booking.primary_guest_id))),
            {"r", "room", "ops.room", "dormitory", "booking", "guest"},
        ),
        (pgd.union(pgd.select(base_cte), pgd.select(base_cte)), {"room"}),
        (pgd.with_(rec_cte, query=pgd.select(rec_cte)), {"region"}),
        (pgd.with_(wcte, query=pgd.select(wcte)), {"room"}),
        (pgd.select(Room).join_lateral(lat_sub), {"room", "booking"}),
        (
            pgd.select(Booking).asof_join(
                DoorEvent,
                on_at=(Booking.created_at, DoorEvent.scanned_at),
                by=(Booking.dormitory_id, DoorEvent.dormitory_id),
            ),
            {"booking", "door_event"},
        ),
        (
            pgd.select(Booking).knn_join(
                DoorEvent,
                on_at=(Booking.created_at, DoorEvent.scanned_at),
                by=(Booking.dormitory_id, DoorEvent.dormitory_id),
                k=2,
            ),
            {"booking", "door_event"},
        ),
        (pgd.insert(Region).values(reg_row).returning(Region), {"region"}),
        (pgd.insert(Region).values([reg_row]), {"region"}),
        (
            pgd.insert(StageGuestFeed).from_select(
                pgd.select(Guest).columns(*src_cols), columns=dst_cols
            ),
            {"stage_guest_feed", "guest"},
        ),
        (
            pgd.update(Room).from_(Dormitory).set(max_guests=2).where(Room.room_id == 1),
            {"room", "dormitory"},
        ),
        (pgd.update(Room).from_(base_cte).set(max_guests=2).where(Room.room_id == 1), {"room"}),
        (pgd.delete(Task).using(Room).where(Task.room_id == Room.room_id), {"task", "room"}),
        (pgd.delete(Task).using(wcte).where(Task.room_id == wcte[Room.room_id]), {"task"}),
        (pgd.merge(Guest), {"guest"}),
        (pgd.merge(Guest).using(StageGuestFeed), {"guest", "stage_guest_feed"}),
        (pgd.merge(Guest).using_rows([sample_stage]), {"guest", "stage_guest_feed"}),
        (pgd.merge(Guest).using(pgd.select(StageGuestFeed)), {"guest", "stage_guest_feed"}),
    ):
        assert expected <= set(dict(_extract_nn(stmt)))

    pq_fn = prepare(lambda min_g: pgd.select(Room).where(Room.max_guests > min_g))
    bound_fn = pq_fn.bind(2)
    assert bound_fn._cov_def_callsite is not None
    assert bound_fn._cov_def_callsite[0].endswith("test_sql_coverage_extraction.py")
    assert "room" in dict(_extract_nn(bound_fn))

    pq_stmt = prepare(pgd.select(Room).where(Room.max_guests > pgd.param("min_g", int)))
    assert pq_stmt.param_names == ("min_g",)
    assert "max_guests" in pq_stmt.sql
    bound_stmt = pq_stmt.bind(min_g=2)
    assert bound_stmt._bound_hydrate_cls is Room
    assert bound_stmt._compile_bound(search_path="alt_schema").sql
    assert bound_stmt._cov_def_callsite is not None
    assert bound_stmt._cov_def_callsite[0].endswith("test_sql_coverage_extraction.py")
    assert "room" in dict(_extract_nn(bound_stmt))

    pq_dml = prepare(pgd.delete(Task).where(Task.task_id == pgd.param("tid", int)))
    assert pq_dml.bind(1)._cov_def_callsite is not None
    with pytest.raises(TypeError, match="at most 1 positional"):
        pq_dml.bind(1, 2)
    with pytest.raises(TypeError, match="multiple values for parameter"):
        pq_dml.bind(1, tid=2)
    with pytest.raises(TypeError, match=r"does not support \*args or \*\*kwargs"):
        prepare(lambda *_args: pgd.select(Room))


def test_sql_cov_internal_edge_branches() -> None:
    rec_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    sch_mod = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov_schema")
    run_mod = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")

    nn_map = dict(sch_mod.cols_for_tables((Region, StageGuestFeed), table_not_null_cols))
    assert {"region", "stage_guest_feed"} <= set(nn_map)
    rng_map = dict(sch_mod.cols_for_tables((Booking, StageGuestFeed), table_range_cols))
    assert (rng_map["booking"], rng_map["desk.booking"], rng_map["stage_guest_feed"]) == (
        ("stay",),
        ("stay",),
        (),
    )

    entry = rec_mod._MutableQueryEntry(
        rec_mod._EntryMeta(
            shape_hash="0123456789abcdef",
            sql="SELECT 1",
            op_tag=None,
            branches=(),
            unprobeable_reason=None,
        )
    )
    entry.record(op_tag="late.tag", callsites=(), hits=None, probe_error="probe boom")
    frozen = entry.freeze(root_path=Path.cwd())
    assert (frozen.op_tag, frozen.probe_errors) == ("late.tag", ("probe boom",))

    rec_probe = SqlCoverageRecorder(SqlCoverageConfig(capture_probe_sql=True, root=Path.cwd()))
    compiled = compile_statement(pgd.select(Region))
    probed, pending = run_mod.prepare_query_probe(pgd.select(Region), compiled)
    assert rec_probe._capture_probe_sql is True
    assert probed is compiled
    assert pending is None

    with rec_probe:
        _, pending_cap = run_mod.prepare_query_probe(pgd.select(Region), compiled)
        assert pending_cap is not None
        rec_probe._record_probe(pending_cap, pending_cap.targets[0][1], [], None)
        rep_cap = rec_probe.report()
        assert rep_cap.root is not None
        assert len(rep_cap.queries) == 1


def test_not_null_extraction_for_aliased_dml_and_projection_subqueries() -> None:
    get_pk_template = importlib.import_module(
        "pgdorm.runtime._primitives._shortcuts"
    ).get_pk_template
    g_alias = Guest.alias("g2")
    upd_alias = (
        pgd.update(Booking)
        .from_(g_alias)
        .set(reference_code="REF-1")
        .where((Booking.primary_guest_id == g_alias.guest_id) & (g_alias.email == "a@b.org"))
    )
    del_alias = (
        pgd.delete(Booking)
        .using(g_alias)
        .where((Booking.primary_guest_id == g_alias.guest_id) & (g_alias.email == "a@b.org"))
    )
    for stmt in (upd_alias, del_alias):
        assert {"booking", "guest", "g2"} <= {tbl for tbl, _ in _extract_nn(stmt)}
        cov = inspect_coverage(stmt)
        assert cov.is_probeable is True
        assert all(b.outcome != "unknown" for b in cov.branches)

    sub_cnt = (
        pgd.select(Room).columns(pgd.func("count", pgd.lit(1), returns=int)).where(Room.room_id > 2)
    )
    sel_sub = pgd.select(Dormitory).columns(
        Dormitory.code,
        pgd.subquery(sub_cnt).alias("room_cnt"),
        (pgd.subquery(sub_cnt) + 1).alias("room_cnt_plus"),
    )
    assert {"dormitory", "room"} <= {tbl for tbl, _ in _extract_nn(sel_sub)}
    cov_sub = inspect_coverage(sel_sub)
    assert cov_sub.is_probeable is True
    assert all(b.outcome != "unknown" for b in cov_sub.branches if "room_id" in b.sql_fragment)

    rcte = pgd.cte("active_rooms", pgd.select(Room).where(Room.room_id > 0))
    hoisted = pgd.select(Dormitory).columns(
        Dormitory.code,
        pgd.subquery(pgd.select(rcte).columns(pgd.func("count", pgd.lit(1)))).alias("c"),
    )
    assert "WITH active_rooms AS" in pgd.compile(hoisted).sql

    pk_col, pk_stmt, _ = get_pk_template(MudBath, None)
    assert pk_col.name == "mud_bath_id"
    assert "mud_bath" in {tbl for tbl, _ in _extract_nn(pk_stmt)}
