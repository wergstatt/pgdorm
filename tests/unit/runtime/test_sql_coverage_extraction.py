import importlib
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.query import lateral, prepare
from pgdorm.query._internal import extract_not_null_cols, table_not_null_cols, table_range_cols
from pgdorm.runtime import SqlCoverageRecorder, inspect_coverage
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

pytestmark = pytest.mark.unit


def test_extract_not_null_cols_all_statement_shapes() -> None:
    guest_cols = table_not_null_cols(Guest)
    assert guest_cols[0] == "guest_id"
    assert "email" in guest_cols
    assert "phone" not in guest_cols  # nullable column excluded

    # StageGuestFeed is temp=True (schema=None)
    stage_map = dict(extract_not_null_cols(pgd.select(StageGuestFeed)))
    assert "stage_guest_feed" in stage_map

    # Aliased select + join + semi_join + subqueries in WHERE
    r_alias = Room.alias("r")
    sub_guest = pgd.select(Guest).where(Guest.guest_id == Booking.primary_guest_id)
    sel = (
        pgd.select(r_alias)
        .join(Dormitory, on=(r_alias.dormitory_id == Dormitory.dormitory_id))
        .semi_join(Booking, on=(Booking.dormitory_id == r_alias.dormitory_id))
        .where(pgd.exists(sub_guest))
    )
    sel_map = dict(extract_not_null_cols(sel))
    assert "r" in sel_map
    assert "room" in sel_map
    assert "ops.room" in sel_map
    assert "dormitory" in sel_map
    assert "booking" in sel_map
    assert "guest" in sel_map

    # CTE (including shared & recursive) + WithQuery + WriteWithQuery
    base_cte = pgd.cte("active_rooms", pgd.select(Room).where(Room.max_guests > 0))
    cte_union = pgd.union(pgd.select(base_cte), pgd.select(base_cte))
    assert "room" in dict(extract_not_null_cols(cte_union))

    rec_cte = pgd.recursive_cte(
        "region_tree",
        pgd.select(Region),
        lambda r: pgd.select(Region).join_cte(r, Region.region_id, r[Region.region_id]),
    )
    wq = pgd.with_(rec_cte, query=pgd.select(rec_cte))
    assert "region" in dict(extract_not_null_cols(wq))

    wcte = pgd.cte("del_rooms", pgd.delete(Room).where(Room.room_id == 1).returning(Room.room_id))
    wwq = pgd.with_(wcte, query=pgd.select(wcte))
    assert "room" in dict(extract_not_null_cols(wwq))

    # Lateral subquery + asof_join + knn_join
    lat_sub = lateral(
        pgd.select(Booking).where(Booking.dormitory_id == Room.dormitory_id), alias="b"
    )
    lat_q = pgd.select(Room).join_lateral(lat_sub)
    assert {"room", "booking"} <= set(dict(extract_not_null_cols(lat_q)))

    asof_q = pgd.select(Booking).asof_join(
        DoorEvent,
        on_at=(Booking.created_at, DoorEvent.scanned_at),
        by=(Booking.dormitory_id, DoorEvent.dormitory_id),
    )
    assert {"booking", "door_event"} <= set(dict(extract_not_null_cols(asof_q)))

    knn_q = pgd.select(Booking).knn_join(
        DoorEvent,
        on_at=(Booking.created_at, DoorEvent.scanned_at),
        by=(Booking.dormitory_id, DoorEvent.dormitory_id),
        k=2,
    )
    assert {"booking", "door_event"} <= set(dict(extract_not_null_cols(knn_q)))

    # DML statements: Insert, InsertMany, InsertFromSelect, Update, Delete, Merge
    ins = pgd.insert(Region).values(Region(code="eu", name="Europe")).returning(Region)
    assert "region" in dict(extract_not_null_cols(ins))

    ins_many = pgd.insert_many(Region, [Region(code="eu", name="Europe")])
    assert "region" in dict(extract_not_null_cols(ins_many))

    ins_sel = pgd.insert(StageGuestFeed).from_select(
        pgd.select(Guest).columns(
            Guest.email, Guest.first_name, Guest.last_name, Guest.species_type_id
        ),
        columns=(
            StageGuestFeed.email,
            StageGuestFeed.first_name,
            StageGuestFeed.last_name,
            StageGuestFeed.species_type_id,
        ),
    )
    assert {"stage_guest_feed", "guest"} <= set(dict(extract_not_null_cols(ins_sel)))

    upd_tbl = pgd.update(Room).from_(Dormitory).set(max_guests=2).where(Room.room_id == 1)
    assert {"room", "dormitory"} <= set(dict(extract_not_null_cols(upd_tbl)))

    upd_cte = pgd.update(Room).from_(base_cte).set(max_guests=2).where(Room.room_id == 1)
    assert "room" in dict(extract_not_null_cols(upd_cte))

    del_tbl = pgd.delete(Task).using(Room).where(Task.room_id == Room.room_id)
    assert {"task", "room"} <= set(dict(extract_not_null_cols(del_tbl)))

    del_wcte = pgd.delete(Task).using(wcte).where(Task.room_id == wcte[Room.room_id])
    assert "task" in dict(extract_not_null_cols(del_wcte))

    m_none = pgd.merge(Guest)
    assert "guest" in dict(extract_not_null_cols(m_none))

    m_tbl = pgd.merge(Guest).using(StageGuestFeed)
    assert {"guest", "stage_guest_feed"} <= set(dict(extract_not_null_cols(m_tbl)))

    m_unnest = pgd.merge(Guest).using_rows(
        [
            StageGuestFeed(
                email="dumbo@dorm.example",
                first_name="Dumbo",
                last_name="Trunk",
                species_type_id=Species.SAVANNA,
            )
        ]
    )
    assert {"guest", "stage_guest_feed"} <= set(dict(extract_not_null_cols(m_unnest)))

    m_sel = pgd.merge(Guest).using(pgd.select(StageGuestFeed))
    assert {"guest", "stage_guest_feed"} <= set(dict(extract_not_null_cols(m_sel)))

    # PreparedQuery callsite & BoundQuery unwrapping
    pq_fn = prepare(lambda min_g: pgd.select(Room).where(Room.max_guests > min_g))
    bound_fn = pq_fn.bind(2)
    assert bound_fn._cov_def_callsite is not None
    assert bound_fn._cov_def_callsite[0].endswith("test_sql_coverage_extraction.py")
    assert "room" in dict(extract_not_null_cols(bound_fn))

    pq_stmt = prepare(pgd.select(Room).where(Room.max_guests > pgd.param("min_g", int)))
    assert pq_stmt.param_names == ("min_g",)
    assert "max_guests" in pq_stmt.sql
    bound_stmt = pq_stmt.bind(min_g=2)
    assert bound_stmt._bound_hydrate_cls is Room
    assert bound_stmt._compile_bound(search_path="alt_schema").sql
    assert bound_stmt._cov_def_callsite is not None
    assert bound_stmt._cov_def_callsite[0].endswith("test_sql_coverage_extraction.py")
    assert "room" in dict(extract_not_null_cols(bound_stmt))

    pq_dml = prepare(pgd.delete(Task).where(Task.task_id == pgd.param("tid", int)))
    bound_dml = pq_dml.bind(1)
    assert bound_dml._cov_def_callsite is not None
    with pytest.raises(TypeError, match="at most 1 positional"):
        pq_dml.bind(1, 2)
    with pytest.raises(TypeError, match="multiple values for parameter"):
        pq_dml.bind(1, tid=2)
    with pytest.raises(TypeError, match=r"does not support \*args or \*\*kwargs"):
        prepare(lambda *_args: pgd.select(Room))


def test_sql_cov_internal_edge_branches() -> None:

    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    sch_mod = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov_schema")
    # cols_for_tables with schema-qualified and schema-less tables
    nn_map = dict(sch_mod.cols_for_tables((Region, StageGuestFeed), table_not_null_cols))
    assert "region" in nn_map
    assert "stage_guest_feed" in nn_map
    rng_map = dict(sch_mod.cols_for_tables((Booking, StageGuestFeed), table_range_cols))
    assert rng_map["booking"] == ("stay",)
    assert rng_map["desk.booking"] == ("stay",)
    assert rng_map["stage_guest_feed"] == ()

    # _MutableQueryEntry op_tag backfill and probe_error recording
    entry = sql_cov_mod._MutableQueryEntry(
        sql_cov_mod._EntryMeta(
            shape_hash="0123456789abcdef",
            sql="SELECT 1",
            op_tag=None,
            branches=(),
            unprobeable_reason=None,
        )
    )
    entry.record(op_tag="late.tag", callsites=(), hits=None, probe_error="probe boom")
    frozen = entry.freeze(root_path=Path.cwd())
    assert frozen.op_tag == "late.tag"
    assert frozen.probe_errors == ("probe boom",)

    # capture_probe_sql=True + explicit root
    from pgdorm.runtime import SqlCoverageConfig

    rec_probe = SqlCoverageRecorder(SqlCoverageConfig(capture_probe_sql=True, root=Path.cwd()))
    assert rec_probe._capture_probe_sql is True

    # prepare_query_probe returns (compiled, None) when no recorder is active
    from pgdorm.query._internal import compile_statement

    compiled = compile_statement(pgd.select(Region))
    probed, pending = importlib.import_module(
        "pgdorm.runtime._sql_cov._probe_runner"
    ).prepare_query_probe(pgd.select(Region), compiled)
    assert probed is compiled
    assert pending is None

    # Record a probe with capture_probe_sql=True to exercise probe_sql/probe_timing capture path
    with rec_probe:
        _, pending_cap = importlib.import_module(
            "pgdorm.runtime._sql_cov._probe_runner"
        ).prepare_query_probe(pgd.select(Region), compiled)
        assert pending_cap is not None
        rec_probe._record_probe(pending_cap, pending_cap.targets[0][1], [], None)
        rep_cap = rec_probe.report()
        assert rep_cap.root is not None
        assert len(rep_cap.queries) == 1


def test_not_null_extraction_for_aliased_dml_and_projection_subqueries() -> None:

    get_pk_template = importlib.import_module(
        "pgdorm.runtime._primitives._shortcuts"
    ).get_pk_template

    # 1. Update.from_(Table.alias) and Delete.using(Table.alias) include aliased NOT NULL columns.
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
        nn_tables = {tbl for tbl, _ in extract_not_null_cols(stmt)}
        assert {"booking", "guest", "g2"}.issubset(nn_tables)
        cov = inspect_coverage(stmt)
        assert cov.is_probeable is True
        assert all(b.outcome != "unknown" for b in cov.branches)

    # 3. Uncorrelated scalar subquery in SELECT columns() (including .alias on subquery & carrier).
    sub_cnt = (
        pgd.select(Room).columns(pgd.func("count", pgd.lit(1), returns=int)).where(Room.room_id > 2)
    )
    scalar_expr = pgd.subquery(sub_cnt).alias("room_cnt")
    carrier_expr = (pgd.subquery(sub_cnt) + 1).alias("room_cnt_plus")
    sel_sub = pgd.select(Dormitory).columns(Dormitory.code, scalar_expr, carrier_expr)
    nn_sub = {tbl for tbl, _ in extract_not_null_cols(sel_sub)}
    assert {"dormitory", "room"}.issubset(nn_sub)
    cov_sub = inspect_coverage(sel_sub)
    assert cov_sub.is_probeable is True
    assert all(b.outcome != "unknown" for b in cov_sub.branches if "room_id" in b.sql_fragment)

    # Scalar subquery inside projection referencing a read CTE still hoists the CTE cleanly.
    rcte = pgd.cte("active_rooms", pgd.select(Room).where(Room.room_id > 0))
    sub_from_cte = pgd.select(rcte).columns(pgd.func("count", pgd.lit(1)))
    hoisted_sel = pgd.select(Dormitory).columns(
        Dormitory.code, pgd.subquery(sub_from_cte).alias("c")
    )
    assert "WITH active_rooms AS" in pgd.compile(hoisted_sel).sql

    # 3. get_pk_template returns the compiled Select statement with NOT NULL info.
    pk_col, pk_stmt, _ = get_pk_template(MudBath, None)
    assert pk_col.name == "mud_bath_id"
    assert "mud_bath" in {tbl for tbl, _ in extract_not_null_cols(pk_stmt)}
