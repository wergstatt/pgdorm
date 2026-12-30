"""Unit tests for writable CTE partial coverage, volatile scoping, SKIP LOCKED, and 0/0 gates."""

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    SqlCoverageReport,
    assert_sql_cov,
    inspect_coverage,
)
from tests.test_support.dorm import Dormitory, Guest, Region, Room

pytestmark = pytest.mark.unit


def test_writable_cte_partial_coverage_independent_and_dependent_parts() -> None:
    # 1. Read CTE + first WriteCte + independent second WriteCte + dependent main query
    active_rooms = pgd.cte(
        "active_rooms",
        pgd.select(Room)
        .columns(Room.room_id, Room.dormitory_id, Room.max_guests)
        .where((Room.max_guests > 1) | (Room.floor == 1)),
    )
    w_upd_dorm = pgd.cte(
        "upd_dorm",
        pgd.update(Dormitory)
        .set(name="active")
        .where(Dormitory.code == "NORTH")
        .returning(Dormitory.dormitory_id),
    )
    w_upd_region = pgd.cte(
        "upd_region",
        pgd.update(Region)
        .set(name="north_region")
        .where(Region.code == "N")
        .returning(Region.region_id),
    )
    w_history = pgd.cte(
        "history",
        pgd.insert(Guest)
        .from_select(
            pgd.select(w_upd_dorm).columns(w_upd_dorm.col("dormitory_id", int)),
            (Guest.guest_id,),
        )
        .returning(Guest.guest_id),
    )

    stmt = pgd.with_(
        active_rooms,
        w_upd_dorm,
        w_upd_region,
        w_history,
        query=pgd.select(w_history).columns(w_history.col("guest_id", int)),
    )
    info = inspect_coverage(stmt)

    # Independent parts (active_rooms + upd_dorm + upd_region) MUST all be measured
    expected_branches = (
        len(inspect_coverage(active_rooms.query).branches)
        + len(inspect_coverage(w_upd_dorm.query).branches)
        + len(inspect_coverage(w_upd_region.query).branches)
    )
    assert len(info.branches) == expected_branches
    assert info.total_count == expected_branches
    assert info.probe_sql is not None
    assert info.probe_timing == "before_main"

    # Dependent parts MUST be reported by CTE name without zeroing measured branches
    assert info.unprobeable_reason is not None
    assert "writable_cte: history depends on upd_dorm" in info.unprobeable_reason
    assert "writable_cte: main query depends on history" in info.unprobeable_reason

    # 2. All-independent WriteWithQuery has 0 unprobeable parts
    indep_stmt = pgd.with_(
        w_upd_dorm,
        w_upd_region,
        query=pgd.select(Room).where(Room.max_guests > 2),
    )
    indep_info = inspect_coverage(indep_stmt)
    assert indep_info.unprobeable_reason is None
    assert len(indep_info.branches) == (
        len(inspect_coverage(w_upd_dorm.query).branches)
        + len(inspect_coverage(w_upd_region.query).branches)
        + len(inspect_coverage(pgd.select(Room).where(Room.max_guests > 2)).branches)
    )


def test_volatile_scoping_allows_clock_timestamp_in_set_and_projections() -> None:
    # clock_timestamp() in UPDATE SET is not evaluated by shadow probe -> probeable!
    upd = (
        pgd.update(Guest)
        .set(first_name=pgd.func("clock_timestamp").cast(str))
        .where(Guest.first_name == "Ada")
    )
    upd_info = inspect_coverage(upd)
    assert upd_info.unprobeable_reason is None
    assert upd_info.probe_sql is not None
    assert len(upd_info.branches) >= 4

    # clock_timestamp() in top-level SELECT projection is not evaluated by shadow probe -> probeable
    sel = (
        pgd.select(Guest)
        .columns(Guest.guest_id, pgd.func("clock_timestamp").alias("ts"))
        .where(Guest.first_name == "Ada")
    )
    sel_info = inspect_coverage(sel)
    assert sel_info.unprobeable_reason is None
    assert sel_info.probe_sql is not None
    assert len(sel_info.branches) >= 2

    # clock_timestamp() inside WHERE or CASE IS evaluated by shadow probe -> still unprobeable!
    bad_where = pgd.select(Guest).where(Guest.created_at < pgd.func("clock_timestamp"))
    assert inspect_coverage(bad_where).unprobeable_reason == "volatile_function:clock_timestamp"

    bad_case = pgd.select(Guest).columns(
        pgd.case((Guest.created_at < pgd.func("clock_timestamp"), 1), else_=0)
    )
    assert inspect_coverage(bad_case).unprobeable_reason == "volatile_function:clock_timestamp"


def test_skip_locked_is_measured_without_locks_and_annotated_in_report() -> None:
    # Classic job-queue claim: FOR UPDATE SKIP LOCKED + clock_timestamp() in SET
    claimed = pgd.cte(
        "claimed",
        pgd.select(Guest)
        .columns(Guest.guest_id)
        .where(Guest.first_name == "Ada")
        .order_by(Guest.guest_id)
        .limit(1)
        .for_update(skip_locked=True),
    )
    claim_upd = pgd.with_(
        claimed,
        query=pgd.update(Guest)
        .set(first_name=pgd.func("clock_timestamp").cast(str))
        .from_(claimed)
        .where(Guest.guest_id == claimed.col("guest_id", int)),
    )
    info = inspect_coverage(claim_upd)
    assert info.unprobeable_reason is None
    assert info.probe_sql is not None
    assert "FOR UPDATE" not in info.probe_sql
    assert "SKIP LOCKED" not in info.probe_sql
    assert any("skip_locked" in n for n in info.probe_notes)
    assert len(info.branches) >= 4

    # Direct SELECT ... FOR UPDATE SKIP LOCKED
    direct = (
        pgd.select(Guest)
        .where(Guest.first_name == "Ada")
        .order_by(Guest.guest_id)
        .limit(1)
        .for_update(skip_locked=True)
    )
    d_info = inspect_coverage(direct)
    assert d_info.unprobeable_reason is None
    assert d_info.probe_sql is not None
    assert "SKIP LOCKED" not in d_info.probe_sql
    assert any("skip_locked" in n for n in d_info.probe_notes)

    rep = SqlCoverageReport(queries=(d_info,))
    term = rep.format_term()
    assert "NOTE skip_locked" in term


def test_zero_branches_does_not_report_100_pct_and_fails_fail_under() -> None:
    empty = SqlCoverageReport()
    assert empty.total_branches == 0
    assert empty.coverage_pct == 0.0
    term = empty.format_term()
    assert "0/0 branches (n/a)" in term
    assert "100.0%" not in term
    assert "0/0 branches, n/a" in empty.to_probes_sql()

    with pytest.raises(AssertionError, match="0/0 coverable branches"):
        empty.assert_min_coverage(0.0)
    with pytest.raises(AssertionError, match="0 coverable branches"):
        assert_sql_cov(empty, fail_under=0.0)


def test_sql_cov_wcte_subquery_merge_safety_and_export_edge_branches() -> None:
    import importlib
    from types import SimpleNamespace
    from typing import Any

    from tests.test_support.dorm import Dormitory, Region

    dml_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_dml")
    mrg_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_merge")
    saf_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_safety")
    set_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_setop_cte")
    sub_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_subquery")
    typ_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_types")
    wcte_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_wcte")
    codec_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov._payload_codec")
    w_mod: Any = importlib.import_module("pgdorm.query._compile._writer")

    # 1. _coverage_types dedup on note_probe / note_unprobeable
    st = typ_mod.ProbeBuilderState(search_path=None, strict=False, safe_functions=frozenset())
    st.note_probe("p1")
    st.note_probe("p1")
    st.note_unprobeable("u1")
    st.note_unprobeable("u1")
    assert st.probe_notes == ["p1"]
    assert st.unprobeable_notes == ["u1"]

    # 2. _coverage_dml: ON CONFLICT DO UPDATE WHERE EXISTS(...) + INSERT RETURNING (SELECT ...)
    sub_exists = pgd.exists(pgd.select(Region).where(Region.code == "EU"))
    sub_scalar = pgd.subquery(
        pgd.select(Region).columns(Region.name).order_by(Region.region_id).limit(1)
    )
    ins_sub = (
        pgd.insert(Region)
        .values(code="EU", name="Europe")
        .on_conflict_do_update(
            Region.code,
            name=pgd.fn.coalesce(sub_scalar, "Europe 2"),
            where=sub_exists,
        )
        .returning(pgd.fn.coalesce(sub_scalar, "none"))
    )
    info_ins = inspect_coverage(ins_sub)
    assert info_ins.probe_sql is not None

    # 3. _coverage_extract: WriteWithQuery with independent DML body (body_probeable=True)
    wc_del = pgd.cte(
        "del_g", pgd.delete(Guest).where(Guest.guest_id == 99).returning(Guest.guest_id)
    )
    ww_dml_body = pgd.with_(
        wc_del,
        query=pgd.update(Region).set(name="Updated").where(Region.code == "EU"),
    )
    info_ww = inspect_coverage(ww_dml_body)
    assert info_ww.probe_sql is not None

    # 4. _coverage_wcte: unqualified ColNode, InSubqueryNode, cycle, RecursiveCte, tainted read CTE
    unqual = pgd.model.ColNode(table=None, name="x")
    refs: set[str] = set()
    wcte_mod._collect_expr_cte_refs(unqual, refs, set())
    assert refs == set()
    in_sq = pgd.model.InSubqueryNode(
        left=Guest.guest_id.to_expr_node(),
        payload=pgd.select(Region).where(Region.region_id == 1),
        negated=False,
    )
    wcte_mod._collect_expr_cte_refs(in_sq, refs, set())
    assert "region" in refs
    sel_once = pgd.select(Region)
    vis: set[int] = set()
    wcte_mod._collect_stmt_cte_refs(sel_once, set(), vis)
    wcte_mod._collect_stmt_cte_refs(sel_once, set(), vis)

    rec_base = pgd.select(Region).columns(Region.region_id, Region.parent_region_id)
    rec = pgd.recursive_cte(
        "r_tree",
        base=rec_base,
        step=lambda r: (
            pgd.select(Region)
            .columns(Region.region_id, Region.parent_region_id)
            .join(r, on=Region.parent_region_id == r.col("region_id", int))
        ),
    )
    assert "region" in wcte_mod.collect_referenced_cte_names(rec)
    tainted_read = pgd.cte(
        "after_del",
        pgd.select(wc_del).columns(wc_del.col("guest_id", int)),
    )
    ww_rec_tainted = pgd.with_(rec, wc_del, tainted_read, query=pgd.select(Region))
    plan_ww = wcte_mod.analyze_write_with(wcte_mod.normalize_write_with(ww_rec_tainted))
    assert any("after_del" in r for r in plan_ww.dependent_reasons)

    # 5. _coverage_merge: CTE source, Table-typed source_rows, subquery in WHEN, invalid source
    src_cte = pgd.cte("src_r", pgd.select(Region).columns(Region.code, Region.name))
    mrg_cte = pgd.with_(
        src_cte,
        query=pgd.merge(Region)
        .using(src_cte)
        .on((Region.code, src_cte.col("code", str)))
        .when_matched_update(
            where=sub_exists, name=pgd.fn.coalesce(sub_scalar, src_cte.col("name", str))
        ),
    )
    assert inspect_coverage(mrg_cte).probe_sql is not None
    mrg_rows = (
        pgd.merge(Dormitory)
        .using_rows([Region(region_id=1, code="EU", name="Europe")])
        .on((Dormitory.name, Region.name))
        .when_matched_update(name=pgd.lit("EU2"))
    )
    assert inspect_coverage(mrg_rows).probe_sql is not None
    with pytest.raises(TypeError, match="Unsupported MERGE source"):
        mrg_mod._merge_source_cte(
            SimpleNamespace(source=object(), source_rows=None),
            w_mod.SqlWriter(),
            lambda *_a: "",
        )

    # 6. _coverage_subquery: WithQuery (Cte, RecursiveCte, SetOp, corr & uncorr) + non-query
    wq_uncorr = pgd.with_(
        src_cte,
        rec,
        query=pgd.select(src_cte)
        .columns(src_cte.col("code", str))
        .union(pgd.select(Region).columns(Region.code)),
    )
    assert sub_mod.is_correlated_query(wq_uncorr) is False
    assert sub_mod.is_correlated_query(pgd.delete(Region)) is False
    assert sub_mod._local_query_aliases(pgd.delete(Region)) == set()

    wq_corr_cte = pgd.cte(
        "c_corr", pgd.select(Dormitory).columns(Dormitory.region_id, Dormitory.name)
    )
    wq_corr = pgd.with_(
        wq_corr_cte,
        query=pgd.select(wq_corr_cte)
        .columns(wq_corr_cte.col("name", str))
        .where(wq_corr_cte.col("region_id", int) == Region.region_id),
    )
    assert sub_mod.is_correlated_query(wq_corr) is True
    sel_with_corr_wq = pgd.select(Region).where(pgd.exists(wq_corr))
    info_corr_wq = inspect_coverage(sel_with_corr_wq)
    assert info_corr_wq.unprobeable_reason is not None
    assert "WithQuery" in info_corr_wq.unprobeable_reason

    # _dispatch_subquery_payload with non-Select/SetOp/WithQuery payload does nothing
    sub_mod._dispatch_subquery_payload(
        pgd.delete(Region),
        ("region", None),
        state=st,
        writer=w_mod.SqlWriter(),
        ctx=importlib.import_module("pgdorm.query._compile._coverage_nullability").NullContext(),
        parts=[],
        cbs=(lambda *_a: None, lambda *_a: ""),
    )

    # 7. _coverage_setop_cte: _wrap_nested_with_parts + nested_cte_sql=None
    parts_out: list[object] = []
    set_mod._wrap_nested_with_parts("c AS (SELECT 1)", [], parts_out)
    assert parts_out == []
    h_part = importlib.import_module("pgdorm.query._compile._coverage_joins").ProbeCtePart(
        name="_h0", sql="SELECT 1", branch_indices=[]
    )
    v_part = importlib.import_module("pgdorm.query._compile._coverage_joins").ProbeCtePart(
        name="_v0", sql="SELECT ARRAY[true]", branch_indices=[0]
    )
    set_mod._wrap_nested_with_parts("c AS (SELECT 1)", [h_part, v_part], parts_out)
    assert len(parts_out) == 1
    wq_empty_ctes = pgd.query._ast.WithQuery(
        ctes=(), query=pgd.select(Region).where(Region.code == "EU")
    )
    set_mod._emit_query_probes(
        wq_empty_ctes,
        st,
        w_mod.SqlWriter(),
        importlib.import_module("pgdorm.query._compile._coverage_nullability").NullContext(),
        parts_out,
        lambda *_a: "",
    )
    assert len(parts_out) >= 2

    # 8. _coverage_safety: NOT branching, unsafe funcs across positions, has_skip_locked(None)
    vol = pgd.func("volatile_boom")
    assert saf_mod._is_branching_node((~(Region.code == "EU")).to_expr_node()) is True
    assert saf_mod.has_skip_locked(None) is False
    # Unsafe in subquery
    sub_vol = pgd.select(Region).where(pgd.exists(pgd.select(Dormitory).where(vol == 1)))
    assert saf_mod.check_probe_safety(sub_vol) is not None
    # Unsafe nested inside non-branching parent wrapping a branching CASE child
    assert (
        saf_mod.check_probe_safety(
            pgd.update(Region).set(
                name=pgd.func("lower", pgd.case((Region.code == "EU", vol.cast(str)), else_="x"))
            )
        )
        is not None
    )
    # Unsafe in CTE source (both wrapped in WithQuery and directly referenced by Select)
    bad_cte = pgd.cte("bad_c", pgd.select(Region).columns(vol.cast(str).alias("v")))
    assert saf_mod.check_probe_safety(pgd.with_(bad_cte, query=pgd.select(bad_cte))) is not None
    assert saf_mod.check_probe_safety(pgd.select(bad_cte)) is not None
    # Unsafe in UPDATE WHERE, UPDATE SET, ON CONFLICT DO UPDATE SET + target_where
    assert saf_mod.check_probe_safety(pgd.update(Region).set(name="a").where(vol == 1)) is not None
    assert (
        saf_mod.check_probe_safety(
            pgd.insert(Region)
            .values(code="EU", name="E")
            .on_conflict_do_update(
                Region.code,
                target_where=Region.code != "",
                name=pgd.case((Region.code == "EU", vol.cast(str)), else_="x"),
            )
        )
        is not None
    )
    # Unsafe in MERGE source, ON pred, WHEN assignment
    bad_src = pgd.select(Region).columns(Region.code, vol.cast(str).alias("v"))
    assert (
        saf_mod.check_probe_safety(
            pgd.merge(Region).using(bad_src).on(Region.code).when_matched_delete()
        )
        is not None
    )
    from dataclasses import replace

    mrg_base = pgd.merge(Region).using(Region).on(Region.code).when_matched_delete()
    assert saf_mod.check_probe_safety(replace(mrg_base, on_pred=(vol == 1))) is not None
    assert (
        saf_mod.check_probe_safety(
            pgd.merge(Region)
            .using(Region)
            .on(Region.code)
            .when_matched_update(name=pgd.case((Region.code == "EU", vol.cast(str)), else_="x"))
        )
        is not None
    )
    # Unsafe in probeable WriteCte
    bad_wc = pgd.cte("bwc", pgd.delete(Region).where(vol == 1).returning(Region.region_id))
    assert saf_mod.check_probe_safety(pgd.with_(bad_wc, query=pgd.select(Region))) is not None
    # Generic stmt fallback with sub-stmts and exprs
    upd_many = pgd.update_many(
        Region, [Region(region_id=1, code="EU", name="E")], fields=(Region.name,)
    )
    assert saf_mod.check_probe_safety(upd_many) is None

    class _DummyExec(pgd.query._ast.Executable):
        def __init__(self, stmts: tuple[object, ...] = (), exprs: tuple[object, ...] = ()) -> None:
            self._ch = SimpleNamespace(sources=(), stmts=stmts, exprs=exprs)

        def children(self) -> Any:
            return self._ch

    d_bad_s = _DummyExec(stmts=(pgd.select(Region).where(vol == 1),))
    d_bad_e = _DummyExec(exprs=(vol == 1,))
    d_ok = _DummyExec(stmts=(pgd.select(Region),), exprs=(Region.code == "EU",))
    assert saf_mod.check_probe_safety(d_bad_s) is not None
    assert saf_mod.check_probe_safety(d_bad_e) is not None
    assert saf_mod.check_probe_safety(d_ok) is None

    # emit_select_probes directly with query_emitter=None exercises _coverage_select fallback
    sel_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_select")
    null_mod: Any = importlib.import_module("pgdorm.query._compile._coverage_nullability")
    direct_parts: list[object] = []
    sel_mod.emit_select_probes(
        pgd.select(Region).where(sub_exists),
        typ_mod.ProbeBuilderState(search_path=None, strict=False, safe_functions=frozenset()),
        w_mod.SqlWriter(subquery_renderer=lambda *_a, **_kw: "SELECT 1"),
        null_mod.NullContext(),
        direct_parts,
        lambda *_a: "SELECT 1",
    )
    assert direct_parts

    # 9. Export formats & payload codec: partial unprobeable with branches + probe_notes
    info_partial = inspect_coverage(ww_rec_tainted)
    assert info_partial.unprobeable_reason is not None
    assert info_partial.branches
    rep_partial = SqlCoverageReport(queries=(info_partial,))
    assert "unprobeable" in rep_partial.format_term()
    info_note = inspect_coverage(
        pgd.select(Guest).where(Guest.first_name == "Ada").for_update(skip_locked=True)
    )
    rep_note = SqlCoverageReport(queries=(info_note,))
    assert "-- (note:" in rep_note.to_probes_sql()
    assert "probe_notes" in rep_note.to_json()
    assert codec_mod is not None
    assert dml_mod is not None
