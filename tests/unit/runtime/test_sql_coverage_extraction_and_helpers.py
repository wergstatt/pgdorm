import importlib
from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm.enums import SqlBranchKind
from pgdorm.query import (
    extract_not_null_cols,
    lateral,
    prepare,
    table_not_null_cols,
)
from pgdorm.runtime import SqlCoverageRecorder
from pgdorm.testing import discover_queries, sql_coverage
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
    stage_map = dict(extract_not_null_cols(pg.select(StageGuestFeed)))
    assert "stage_guest_feed" in stage_map

    # Aliased select + join + semi_join + subqueries in WHERE
    r_alias = Room.alias("r")
    sub_guest = pg.select(Guest).where(Guest.guest_id == Booking.primary_guest_id)
    sel = (
        pg.select(r_alias)
        .join(Dormitory, on=(r_alias.dormitory_id == Dormitory.dormitory_id))
        .semi_join(Booking, on=(Booking.dormitory_id == r_alias.dormitory_id))
        .where(pg.exists(sub_guest))
    )
    sel_map = dict(extract_not_null_cols(sel))
    assert "r" in sel_map
    assert "room" in sel_map
    assert "ops.room" in sel_map
    assert "dormitory" in sel_map
    assert "booking" in sel_map
    assert "guest" in sel_map

    # CTE (including shared & recursive) + WithQuery + WriteWithQuery
    base_cte = pg.cte("active_rooms", pg.select(Room).where(Room.max_guests > 0))
    cte_union = pg.union(pg.select(base_cte), pg.select(base_cte))
    assert "room" in dict(extract_not_null_cols(cte_union))

    rec_cte = pg.recursive_cte(
        "region_tree",
        pg.select(Region),
        lambda r: pg.select(Region).join_cte(r, Region.region_id, r[Region.region_id]),
    )
    wq = pg.with_(rec_cte, query=pg.select(rec_cte))
    assert "region" in dict(extract_not_null_cols(wq))

    wcte = pg.cte("del_rooms", pg.delete(Room).where(Room.room_id == 1).returning(Room.room_id))
    wwq = pg.with_(wcte, query=pg.select(wcte))
    assert "room" in dict(extract_not_null_cols(wwq))

    # Lateral subquery + asof_join + knn_join
    lat_sub = lateral(
        pg.select(Booking).where(Booking.dormitory_id == Room.dormitory_id), alias="b"
    )
    lat_q = pg.select(Room).join_lateral(lat_sub)
    assert {"room", "booking"} <= set(dict(extract_not_null_cols(lat_q)))

    asof_q = pg.select(Booking).asof_join(
        DoorEvent,
        on_at=(Booking.created_at, DoorEvent.scanned_at),
        by=(Booking.dormitory_id, DoorEvent.dormitory_id),
    )
    assert {"booking", "door_event"} <= set(dict(extract_not_null_cols(asof_q)))

    knn_q = pg.select(Booking).knn_join(
        DoorEvent,
        on_at=(Booking.created_at, DoorEvent.scanned_at),
        by=(Booking.dormitory_id, DoorEvent.dormitory_id),
        k=2,
    )
    assert {"booking", "door_event"} <= set(dict(extract_not_null_cols(knn_q)))

    # DML statements: Insert, InsertMany, InsertFromSelect, Update, Delete, Merge
    ins = pg.insert(Region).values(Region(code="eu", name="Europe")).returning(Region)
    assert "region" in dict(extract_not_null_cols(ins))

    ins_many = pg.insert_many(Region, [Region(code="eu", name="Europe")])
    assert "region" in dict(extract_not_null_cols(ins_many))

    ins_sel = pg.insert(StageGuestFeed).from_select(
        pg.select(Guest).columns(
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

    upd_tbl = pg.update(Room).from_(Dormitory).set(max_guests=2).where(Room.room_id == 1)
    assert {"room", "dormitory"} <= set(dict(extract_not_null_cols(upd_tbl)))

    upd_cte = pg.update(Room).from_(base_cte).set(max_guests=2).where(Room.room_id == 1)
    assert "room" in dict(extract_not_null_cols(upd_cte))

    del_tbl = pg.delete(Task).using(Room).where(Task.room_id == Room.room_id)
    assert {"task", "room"} <= set(dict(extract_not_null_cols(del_tbl)))

    del_wcte = pg.delete(Task).using(wcte).where(Task.room_id == wcte[Room.room_id])
    assert "task" in dict(extract_not_null_cols(del_wcte))

    m_none = pg.merge(Guest)
    assert "guest" in dict(extract_not_null_cols(m_none))

    m_tbl = pg.merge(Guest).using(StageGuestFeed)
    assert {"guest", "stage_guest_feed"} <= set(dict(extract_not_null_cols(m_tbl)))

    m_unnest = pg.merge(Guest).using_rows(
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

    m_sel = pg.merge(Guest).using(pg.select(StageGuestFeed))
    assert {"guest", "stage_guest_feed"} <= set(dict(extract_not_null_cols(m_sel)))

    # PreparedQuery callsite & BoundQuery unwrapping
    pq_fn = prepare(lambda min_g: pg.select(Room).where(Room.max_guests > min_g))
    bound_fn = pq_fn.bind(2)
    assert bound_fn._cov_def_callsite is not None
    assert bound_fn._cov_def_callsite[0].endswith("test_sql_coverage_extraction_and_helpers.py")
    assert "room" in dict(extract_not_null_cols(bound_fn))

    pq_stmt = prepare(pg.select(Room).where(Room.max_guests > pg.param("min_g", int)))
    assert pq_stmt.param_names == ("min_g",)
    assert "max_guests" in pq_stmt.sql
    bound_stmt = pq_stmt.bind(min_g=2)
    assert bound_stmt._bound_hydrate_cls is Room
    assert bound_stmt._compile_bound(search_path="alt_schema").sql
    assert bound_stmt._cov_def_callsite is not None
    assert bound_stmt._cov_def_callsite[0].endswith("test_sql_coverage_extraction_and_helpers.py")
    assert "room" in dict(extract_not_null_cols(bound_stmt))

    pq_dml = prepare(pg.delete(Task).where(Task.task_id == pg.param("tid", int)))
    bound_dml = pq_dml.bind(1)
    assert bound_dml._cov_def_callsite is not None
    with pytest.raises(TypeError, match="at most 1 positional"):
        pq_dml.bind(1, 2)
    with pytest.raises(TypeError, match="multiple values for parameter"):
        pq_dml.bind(1, tid=2)
    with pytest.raises(TypeError, match=r"does not support \*args or \*\*kwargs"):
        prepare(lambda *_args: pg.select(Room))


def test_sql_cov_internal_edge_branches() -> None:
    import importlib

    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov")
    sch_mod = importlib.import_module("pgdorm.runtime._sql_cov_schema")
    # cols_for_tables with schema-qualified and schema-less tables
    nn_map = dict(sch_mod.cols_for_tables((Region, StageGuestFeed), pg.query.table_not_null_cols))
    assert "region" in nn_map
    assert "stage_guest_feed" in nn_map
    rng_map = dict(sch_mod.cols_for_tables((Booking, StageGuestFeed), pg.query.table_range_cols))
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
    rec_probe = SqlCoverageRecorder(capture_probe_sql=True, root=Path.cwd())
    assert rec_probe._capture_probe_sql is True

    # prepare_query_probe returns (compiled, None) when no recorder is active
    from pgdorm.query import compile_statement

    compiled = compile_statement(pg.select(Region))
    probed, pending = sql_cov_mod.prepare_query_probe(pg.select(Region), compiled)
    assert probed is compiled
    assert pending is None

    # Record a probe with capture_probe_sql=True to exercise probe_sql/probe_timing capture path
    with rec_probe:
        _, pending_cap = sql_cov_mod.prepare_query_probe(pg.select(Region), compiled)
        assert pending_cap is not None
        rec_probe._record_probe(pending_cap, pending_cap.targets[0][1], [], None)
        rep_cap = rec_probe.report()
        assert rep_cap.root is not None
        assert len(rep_cap.queries) == 1


def test_not_null_extraction_for_aliased_dml_and_projection_subqueries() -> None:
    import importlib

    get_pk_template = importlib.import_module("pgdorm.runtime._shortcuts").get_pk_template

    # 1. Update.from_(Table.alias) and Delete.using(Table.alias) include aliased NOT NULL columns.
    g_alias = Guest.alias("g2")
    upd_alias = (
        pg.update(Booking)
        .from_(g_alias)
        .set(reference_code="REF-1")
        .where((Booking.primary_guest_id == g_alias.guest_id) & (g_alias.email == "a@b.org"))
    )
    del_alias = (
        pg.delete(Booking)
        .using(g_alias)
        .where((Booking.primary_guest_id == g_alias.guest_id) & (g_alias.email == "a@b.org"))
    )
    for stmt in (upd_alias, del_alias):
        nn_tables = {tbl for tbl, _ in extract_not_null_cols(stmt)}
        assert {"booking", "guest", "g2"}.issubset(nn_tables)
        cov = pg.inspect_coverage(stmt)
        assert cov.is_probeable is True
        assert all(b.outcome != "unknown" for b in cov.branches)

    # 3. Uncorrelated scalar subquery in SELECT columns() (including .alias on subquery & carrier).
    sub_cnt = pg.select(Room).columns(pg.func("count", pg.lit(1))).where(Room.room_id > 2)
    scalar_expr = pg.subquery(sub_cnt).alias("room_cnt")
    carrier_expr = (pg.subquery(sub_cnt) + 1).alias("room_cnt_plus")
    sel_sub = pg.select(Dormitory).columns(Dormitory.code, scalar_expr, carrier_expr)
    nn_sub = {tbl for tbl, _ in extract_not_null_cols(sel_sub)}
    assert {"dormitory", "room"}.issubset(nn_sub)
    cov_sub = pg.inspect_coverage(sel_sub)
    assert cov_sub.is_probeable is True
    assert all(b.outcome != "unknown" for b in cov_sub.branches if "room_id" in b.sql_fragment)

    # Scalar subquery inside projection referencing a read CTE still hoists the CTE cleanly.
    rcte = pg.cte("active_rooms", pg.select(Room).where(Room.room_id > 0))
    sub_from_cte = pg.select(rcte).columns(pg.func("count", pg.lit(1)))
    hoisted_sel = pg.select(Dormitory).columns(Dormitory.code, pg.subquery(sub_from_cte).alias("c"))
    assert "WITH active_rooms AS" in pg.compile(hoisted_sel).sql

    # 3. get_pk_template returns the compiled Select statement with NOT NULL info.
    pk_col, pk_stmt, _ = get_pk_template(MudBath, None)
    assert pk_col.name == "mud_bath_id"
    assert "mud_bath" in {tbl for tbl, _ in extract_not_null_cols(pk_stmt)}


def test_coverage_helper_edge_cases_and_discover_fallbacks(tmp_path: Path) -> None:
    import asyncio
    import sys
    from types import SimpleNamespace
    from typing import Any, cast

    import _variants as variants_mod
    import extensions_and_jsonb as ext_mod
    from tests.test_support.model_fixtures import RangeOnlyBooking

    cov_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov")
    cat_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov_catalog")
    sch_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov_schema")
    rls_mod: Any = importlib.import_module("pgdorm.testing._rls_cov")

    # 1. _sql_cov helper edges: _table_def_callsite, _rollup_table_from_key,
    #    _normalize_rollup_specs, _fold_rollup_hits, _collect_unexecuted_prepared dedup,
    #    _record_saturated_exec missing entry, _record_rollup_groups empty, finish_probe.
    loc_cls = type("LocTbl", (), {"__pg_source_location__": ("src/t.py", 7, "LocTbl")})
    loc_cs = cov_mod._table_def_callsite(loc_cls)
    assert loc_cs is not None
    assert loc_cs.line == 7
    dyn_cls = type("DynTbl", (), {})
    assert cov_mod._table_def_callsite(dyn_cls) is None
    assert cov_mod._rollup_table_from_key("nocolon", {}) is None

    fake_specs = [
        SimpleNamespace(
            index=0,
            kind="where_clause",
            outcome="kept",
            sql_fragment="x = 1",
            description="wc",
            decision_id=0,
        ),
        SimpleNamespace(
            index=1,
            kind="join_predicate",
            outcome="true",
            sql_fragment="t.k = 1",
            description="jp",
            decision_id=1,
        ),
    ]
    norm_br, kept = cov_mod._normalize_rollup_specs(fake_specs, is_table_filter=True)
    assert len(norm_br) == 1
    assert norm_br[0].kind is SqlBranchKind.WHERE_PREDICATE
    assert kept == [1]

    assert cov_mod._fold_rollup_hits(None, [0], 2) is None
    assert cov_mod._fold_rollup_hits([True], [0], 0) is None
    assert cov_mod._fold_rollup_hits([False, True], [0, 1], 2) == [False, True]

    dup_a = prepare(lambda n: pg.select(Guest).where(Guest.peanut_points > n).tag("dup.prep"))
    dup_b = prepare(lambda n: pg.select(Guest).where(Guest.peanut_points > n).tag("dup.prep"))
    this_file = str(Path(__file__).resolve())
    with sql_coverage(sources=(this_file,), include_unexecuted_prepared=True) as cov_dup:
        pass
    assert sum(1 for q in cov_dup.report().queries if q.op_tag == "dup.prep") == 1
    with sql_coverage(
        sources=(str(tmp_path / "other.py"),), include_unexecuted_prepared=True
    ) as cov_miss:
        pass
    assert cov_miss.report().queries == ()
    del dup_a, dup_b

    with SqlCoverageRecorder.pause():
        assert cov_mod._active_recorders() == ()

    rec = SqlCoverageRecorder()
    sat_main = cov_mod._MutableQueryEntry(
        cov_mod._EntryMeta(
            shape_hash="sat_main_00000001",
            sql="SELECT 1",
            op_tag=None,
            branches=(),
            unprobeable_reason=None,
        )
    )
    sat_main.executions = 1
    sat_main.rollup_hashes.append("missing_rollup_01")
    rec._entries["sat_main_00000001"] = sat_main
    assert rec._is_saturated("sat_main_00000001") is False
    rec.reset()
    pending = cov_mod._PendingProbe(
        probe=None,
        shape_hash="deadbeef00000001",
        sql="SELECT 1",
        op_tag=None,
        targets=((rec, ()),),
        unprobeable_ack_reason=None,
    )
    rec._record_saturated_exec(pending, ())
    rec._record_rollup_groups(
        pending,
        cast(Any, {"table_filter:missing:only_wc": [fake_specs[0]]}),
        (),
        [True],
    )
    assert rec.report().queries == ()
    cov_mod.finish_probe_if_completed(pending)

    # 2. _sql_cov_catalog edges: aggregate/window/mixed overloads, cache clear, error & bad rows.
    safe_funcs, _ = cat_mod.classify_safe_functions(
        [
            ("public", "agg_fn", "i", False, "a"),
            ("public", "win_fn", "s", False, "w"),
            ("public", "clash_fn", "i", False, "f"),
            ("public", "clash_fn", "i", False, "a"),
        ],
        search_path="public",
    )
    safe_map = dict(safe_funcs)
    assert safe_map["public.agg_fn"] == "aggregate"
    assert safe_map["public.win_fn"] == "window"
    assert "public.clash_fn" not in safe_map
    cat_mod.clear_safe_function_cache()

    compiled_unknown = pg.query.compile_statement(
        pg.select(Guest).where(pg.func("custom_scalar_fn", Guest.peanut_points) > 0)
    )

    class _ErrRust:
        pool_id = 999_001

        async def execute_compiled_silent(self, _q: object) -> tuple[list[object], int]:
            raise RuntimeError("catalog unavailable")

    class _MixedRowsRust:
        pool_id = 999_002

        async def execute_compiled_silent(self, _q: object) -> tuple[list[object], int]:
            return [("public", "custom_scalar_fn", "i", False, "f"), "malformed"], 0

    recorded: list[str] = []

    def _rec_cb(_tbl: object, rkey: str, _br: object, _hits: object) -> None:
        recorded.append(rkey)

    async def _run_async_checks() -> None:
        assert (
            await cat_mod.ensure_safe_functions(_ErrRust(), compiled_unknown, search_path=None)
            == ()
        )
        loaded = await cat_mod.ensure_safe_functions(
            _MixedRowsRust(), compiled_unknown, search_path=None
        )
        assert ("public.custom_scalar_fn", "scalar") in loaded
        # LRU eviction bounds _POOL_SAFE_FUNCS at _MAX_CACHED_POOLS.
        for idx in range(cat_mod._MAX_CACHED_POOLS + 2):

            class _TempRust:
                pool_id = 1_000_000 + idx

                async def execute_compiled_silent(self, _q: object) -> tuple[list[object], int]:
                    return [("public", "custom_scalar_fn", "i", False, "f")], 0

            await cat_mod.ensure_safe_functions(_TempRust(), compiled_unknown, search_path=None)
        assert len(cat_mod._POOL_SAFE_FUNCS) == cat_mod._MAX_CACHED_POOLS
        # Re-hitting an existing entry moves it to the MRU position.
        first_key = next(iter(cat_mod._POOL_SAFE_FUNCS))

        class _HitRust:
            pool_id = first_key[0]

            async def execute_compiled_silent(self, _q: object) -> tuple[list[object], int]:
                raise AssertionError("expected cache hit")

        await cat_mod.ensure_safe_functions(_HitRust(), compiled_unknown, search_path=first_key[1])
        assert next(reversed(cat_mod._POOL_SAFE_FUNCS)) == first_key
        cat_mod.clear_safe_function_cache()
        assert await sch_mod._exec_silent_rows(_ErrRust(), compiled_unknown) is None
        await sch_mod._probe_exclude_predicates(
            _ErrRust(), RangeOnlyBooking, search_path=None, record_rollup=_rec_cb
        )
        await sch_mod._probe_exclude_predicates(
            _ErrRust(), ext_mod.CabanaHold, search_path=None, record_rollup=_rec_cb
        )
        await sch_mod._probe_generated_columns(
            _ErrRust(), variants_mod.Step2.Room, search_path=None, record_rollup=_rec_cb
        )

    asyncio.run(_run_async_checks())

    # 3. _sql_cov_schema edges: unenforced check, non-partial exclude, mismatched exclusion,
    #    and non-writing policy outcomes.
    fake_tbl = SimpleNamespace(
        __pg_schema__="public",
        __pg_table__="fake",
        __pg_resolved_checks__=(
            SimpleNamespace(enforced=False, expr=None, name="ck", expr_sql="x"),
        ),
        __pg_resolved_excludes__=(
            SimpleNamespace(where_expr=None, where_sql=None, name="ex_full"),
            SimpleNamespace(where_expr=Guest.peanut_points > 0, where_sql="x > 0", name="ex_part"),
        ),
        __pg_resolved_policies__=(
            SimpleNamespace(
                name="pol_ins",
                cmd=pg.enums.PolicyCmd.INSERT,
                roles=("app",),
                with_check_expr=Guest.peanut_points > 0,
                with_check_sql="x > 0",
            ),
        ),
    )
    sch_mod._record_check_outcomes(
        fake_tbl, "fake", wrote_rows=True, exc=None, record_rollup=_rec_cb
    )
    sch_mod._record_exclude_violation(
        fake_tbl, "fake", SimpleNamespace(constraint="other_ex"), _rec_cb
    )
    sch_mod._record_policy_with_check(
        fake_tbl,
        "fake",
        dml_verb="INSERT",
        active_role="app",
        wrote_rows=False,
        exc=None,
        record_rollup=_rec_cb,
    )
    assert recorded == []

    # 4. _discover.py edges: plain non-package module, unannotated fn, default arg,
    #    bad __annotate__, bad __signature__, and builder returning None.
    mod_file = tmp_path / "single_query_mod.py"
    mod_file.write_text(
        """
import pgdorm as pg
from pgdorm.typing import Select
from tests.test_support.dorm import Guest

def unannotated():
    return pg.select(Guest)

def with_default(limit: int = 5) -> Select[Guest]:
    return pg.select(Guest).limit(limit).tag("disc.default")

def returns_none() -> Select[Guest]:
    return None

def bad_annotate() -> Select[Guest]:
    return pg.select(Guest)

def _boom(_fmt: int) -> dict[str, object]:
    raise NameError("broken")

bad_annotate.__annotate__ = _boom

def bad_sig() -> Select[Guest]:
    return pg.select(Guest)

bad_sig.__signature__ = "not-a-signature"
""",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        plain_found = discover_queries("single_query_mod")
        assert len(plain_found) == 1
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("single_query_mod", None)

    # 5. _rls_cov.py edges: schema-less table key + dynamic table callsite fallback.
    assert rls_mod._table_key(StageGuestFeed) == "stage_guest_feed"
    assert rls_mod._table_callsite(dyn_cls) == ()
