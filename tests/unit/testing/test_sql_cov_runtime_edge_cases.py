"""Unit tests for edge cases in `pgdorm.runtime._sql_cov` internals."""

import importlib
import importlib.machinery
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import pgdorm as pgd
from pgdorm.enums import PolicyCmd, SqlBranchKind
from pgdorm.model import TableInfo
from pgdorm.runtime import SqlBranch, SqlCallsite, SqlCoverageConfig, SqlCoverageRecorder
from tests.test_support.dorm import Dormitory

_codec = importlib.import_module("pgdorm.runtime._sql_cov._payload_codec")
_runner = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")
_rec_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
_entry_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
_cat_mod = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
_sch_mod = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov_schema")

_parse_branches = _codec._parse_branches
_parse_callsites = _codec._parse_callsites
_parse_str_list = _codec._parse_str_list
_dml_match_hit = _runner._dml_match_hit
_extract_def_callsite = _runner._extract_def_callsite
_extract_param_names = _runner._extract_param_names
_is_shortcut_dml_call = _runner._is_shortcut_dml_call
_register_rollup_tables = _runner._register_rollup_tables
_select_tables_of = _runner._select_tables_of
finish_probe_if_completed = _runner.finish_probe_if_completed
_filter_non_strict = _rec_mod._filter_non_strict
_strip_rollup_branches = _rec_mod._strip_rollup_branches
_EntryMeta = _entry_mod._EntryMeta
_is_attributable_frame = _entry_mod._is_attributable_frame
_is_plumbing_frame = _entry_mod._is_plumbing_frame
_MutableQueryEntry = _entry_mod._MutableQueryEntry
_table_def_callsite = _entry_mod._table_def_callsite
_matches_omit = _cov_mod._matches_omit
_PendingExtras = _cov_mod._PendingExtras
_PendingProbe = _cov_mod._PendingProbe
_rollup_table_from_key = _cov_mod._rollup_table_from_key
_spec_to_root = _cov_mod._spec_to_root
_validate_str_seq = _cov_mod._validate_str_seq
_cache_put = _cat_mod._cache_put
_classify_proc_row = _cat_mod._classify_proc_row
_needs_catalog_lookup = _cat_mod._needs_catalog_lookup
clear_safe_function_cache = _cat_mod.clear_safe_function_cache
ensure_safe_functions = _cat_mod.ensure_safe_functions
_bool_generated_cols = _sch_mod._bool_generated_cols
_policy_matches_verb = _sch_mod._policy_matches_verb
_record_exclude_violation = _sch_mod._record_exclude_violation
_record_policy_with_check = _sch_mod._record_policy_with_check
cols_for_tables = _sch_mod.cols_for_tables


def test_payload_codec_validation_errors() -> None:
    with pytest.raises(TypeError, match="Expected list for 'callsites'"):
        _parse_callsites("bad")
    with pytest.raises(TypeError, match="Expected object inside 'callsites'"):
        _parse_callsites(["bad"])
    with pytest.raises(TypeError, match="Expected list for 'branches'"):
        _parse_branches("bad")
    with pytest.raises(TypeError, match="Expected object inside 'branches'"):
        _parse_branches(["bad"])
    assert _parse_str_list(None, "probe_errors") == ()


def test_sql_cov_config_and_source_helpers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="sequence of strings, got int"):
        _validate_str_seq(42, "sources")

    # _spec_to_root: submodule_search_locations with nonexistent dirs + origin nonexistent
    spec_pkg_missing = importlib.machinery.ModuleSpec("fake_pkg", None, is_package=True)
    spec_pkg_missing.submodule_search_locations = [str(tmp_path / "nope")]
    assert _spec_to_root(spec_pkg_missing) is None

    spec_mod_missing = importlib.machinery.ModuleSpec(
        "fake_mod", None, origin=str(tmp_path / "missing.py")
    )
    assert _spec_to_root(spec_mod_missing) is None

    # _matches_omit when file is outside root_path (ValueError fallback) and when relative path
    outside = Path("/outside/other.py")
    assert _matches_omit(str(outside), ("*other.py",), tmp_path) is True
    assert _matches_omit("relative/file.py", ("relative/*",), tmp_path) is True

    # _rollup_table_from_key bare-name fallback
    tbl_obj = type("DummyTbl", (), {})
    assert _rollup_table_from_key("table_filter:s.my_tbl:chk", {"my_tbl": tbl_obj}) is tbl_obj
    assert _rollup_table_from_key("table_filter:s.missing:chk", {"my_tbl": tbl_obj}) is None


async def test_sql_cov_catalog_edge_cases() -> None:
    clear_safe_function_cache()
    by_name: dict[str, set[str]] = {}
    unsafe: set[str] = set()
    _classify_proc_row((123, "fn", "i", False, "f"), frozenset(), by_name, unsafe)
    assert not by_name
    assert not unsafe

    # _needs_catalog_lookup when compiled has has_unknown_functions() -> False
    compiled_no_unk = SimpleNamespace(has_unknown_functions=lambda: False)
    assert _needs_catalog_lookup(compiled_no_unk) is False

    class _Engine:
        pool_id = 99991

        async def execute_compiled_silent(self, _c: object) -> tuple[list[object], int | None]:
            return ([], None)

    safe = await ensure_safe_functions(cast(Any, _Engine()), compiled_no_unk, search_path="public")
    assert safe == ()

    # _cache_put updating an existing key
    _cache_put((99991, "public"), (("fn1", "scalar"),))
    _cache_put((99991, "public"), (("fn2", "scalar"),))
    clear_safe_function_cache()


def test_sql_cov_schema_edge_cases() -> None:
    # cols_for_tables skips nameless table
    nameless = type("Nameless", (), {"__pg_meta__": TableInfo(table="")})
    assert cols_for_tables([nameless], lambda _t: ("a",)) == ()

    # _record_exclude_violation: no constraint_name, and exclude without where_expr
    recorded: list[object] = []

    def _rec(
        tbl: type[object], rkey: str, branches: tuple[SqlBranch, ...], hits: list[bool]
    ) -> None:
        recorded.append((tbl, rkey, branches, hits))

    tbl_ex = type(
        "ExTbl",
        (),
        {
            "__pg_meta__": TableInfo(
                resolved_excludes=(  # ty: ignore[invalid-argument-type]
                    SimpleNamespace(name="ex_no_where", where_expr=None, where_sql=None),
                )
            )
        },
    )
    _record_exclude_violation(tbl_ex, "s.t", SimpleNamespace(constraint_name=None), _rec)
    _record_exclude_violation(tbl_ex, "s.t", SimpleNamespace(constraint_name="ex_no_where"), _rec)
    assert recorded == []

    # _policy_matches_verb ALL and role filtering
    assert _policy_matches_verb(PolicyCmd.ALL, "INSERT") is True
    assert _policy_matches_verb("ALL", "UPDATE") is True
    tbl_pol = type(
        "PolTbl",
        (),
        {
            "__pg_meta__": TableInfo(
                resolved_policies=(  # ty: ignore[invalid-argument-type]
                    SimpleNamespace(
                        name="p_other_role",
                        cmd=PolicyCmd.INSERT,
                        roles=("other_role",),
                        with_check_expr=object(),
                        with_check_sql="true",
                    ),
                )
            )
        },
    )
    _record_policy_with_check(
        tbl_pol,
        "s.t",
        dml_verb="INSERT",
        active_role="app_role",
        wrote_rows=True,
        exc=None,
        record_rollup=_rec,
    )
    assert recorded == []

    # _bool_generated_cols skips non-boolean generated col
    non_bool_tbl = type(
        "GenTbl",
        (),
        {
            "__pg_meta__": TableInfo(
                generated=(SimpleNamespace(col=SimpleNamespace(pg_type="text", name="x")),)  # ty: ignore[invalid-argument-type]
            )
        },
    )
    assert _bool_generated_cols(non_bool_tbl) == []


def test_probe_runner_and_recorder_edge_cases() -> None:
    # _extract_def_callsite with bad types inside 3-tuple
    assert _extract_def_callsite(SimpleNamespace(_cov_def_callsite=(1, "bad", 3))) is None
    # _extract_param_names with list/tuple
    assert _extract_param_names(SimpleNamespace(param_names=["a", "b"])) == ("a", "b")
    # _register_rollup_tables skips nameless table
    rt: dict[str, type[object]] = {}
    _register_rollup_tables(rt, [type("NoName", (), {"__pg_meta__": TableInfo(table="")})])
    assert rt == {}
    # _is_shortcut_dml_call from test frame returns False cleanly
    assert _is_shortcut_dml_call() is False
    # _select_tables_of with PreparedQuery wrapper
    wrapped = pgd.prepare(lambda: pgd.select(Dormitory))
    assert _select_tables_of(wrapped) == [Dormitory]
    # _dml_match_hit unknown outcome
    assert _dml_match_hit("unknown_outcome", 1) is False

    # finish_probe_if_completed: None, completed, and unprobed-with-hits
    finish_probe_if_completed(None)
    done_pending = _PendingProbe(
        probe=None, shape_hash="h0", sql="SELECT 1", op_tag=None, targets=()
    )
    done_pending.completed = True
    finish_probe_if_completed(done_pending)

    live_pending = _PendingProbe(
        probe=None,
        shape_hash="h1",
        sql="SELECT 1",
        op_tag=None,
        targets=(),
        extras=_PendingExtras(),
    )
    finish_probe_if_completed(live_pending, hits=[True])
    assert live_pending.completed is True

    # _filter_non_strict & _strip_rollup_branches fast-path returns
    b1 = SqlBranch(
        branch_id="b1",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="true",
        sql_fragment="x = 1",
        description="d",
    )
    assert _filter_non_strict((b1,), [True]) == ((b1,), [True])
    probe_no_rollup = SimpleNamespace(
        branches=(SimpleNamespace(index=0, branch_id="b1", rollup_key=None),)
    )
    assert _strip_rollup_branches(cast(Any, probe_no_rollup), (b1,), [True]) == ((b1,), [True])

    # Recorder nested exit out-of-order + rollup saturation check + _record_saturated_exec miss
    r1 = SqlCoverageRecorder(SqlCoverageConfig(include_unexecuted_prepared=True))
    r2 = SqlCoverageRecorder(SqlCoverageConfig())
    r1.__enter__()
    r2.__enter__()
    # Exit r1 before r2 (non-LIFO branch in __exit__)
    r1.__exit__(None, None, None)
    r2.__exit__(None, None, None)

    entry = _MutableQueryEntry(
        _EntryMeta(
            shape_hash="sh1", sql="SELECT 1", op_tag=None, branches=(b1,), unprobeable_reason=None
        )
    )
    entry.record(op_tag=None, callsites=(), hits=[True], probe_error=None, count_execution=False)
    assert entry.executions == 0
    entry.record(op_tag=None, callsites=(), hits=[True], probe_error=None)
    entry.rollup_hashes.append("missing_rollup")
    r1._entries["sh1"] = entry
    assert r1._is_saturated("sh1") is False
    # Add covered rollup entry -> saturated True
    r_entry = _MutableQueryEntry(
        _EntryMeta(
            shape_hash="missing_rollup",
            sql="-- r",
            op_tag="r",
            branches=(b1,),
            unprobeable_reason=None,
        )
    )
    r_entry.record(op_tag="r", callsites=(), hits=[True], probe_error=None)
    r1._entries["missing_rollup"] = r_entry
    assert r1._is_saturated("sh1") is True
    # _record_saturated_exec when shape_hash not in _entries
    r1._record_saturated_exec(live_pending, ())

    # _recorder_entry helpers: _table_def_callsite 2-tuple & 3-tuple & bad, plumbing/attributable
    assert (
        _table_def_callsite(
            cast(
                Any,
                SimpleNamespace(__name__="T", __pg_meta__=TableInfo(source_location=("a.py", 3))),
            )
        )
        is not None
    )
    assert (
        _table_def_callsite(
            cast(
                Any,
                SimpleNamespace(
                    __name__="T",
                    __pg_meta__=TableInfo(source_location=("a.py", 3, "fn")),  # ty: ignore[invalid-argument-type]
                ),
            )
        )
        is not None
    )
    assert (
        _table_def_callsite(
            cast(
                Any,
                SimpleNamespace(
                    __name__="T",
                    __pg_meta__=TableInfo(source_location=(1, "x")),  # ty: ignore[invalid-argument-type]
                ),
            )
        )
        is None
    )
    pkg_dir = Path(pgd.__file__).resolve().parent
    assert _is_plumbing_frame(pkg_dir / "testing" / "_assertions.py") is True
    assert _is_attributable_frame(pkg_dir / "migrate" / "cli.py") is True
    assert _is_attributable_frame(Path("/app/user_app.py")) is True


def test_recorder_and_callsite_fallback_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    _relativize_callsite = _rec_mod._relativize_callsite
    capture_callsite = _entry_mod.capture_callsite
    _SCOPED_RECORDERS = _cov_mod._SCOPED_RECORDERS

    # 1. _filter_non_strict and _strip_rollup_branches with hits=None
    strict_b = SqlBranch(
        branch_id="s1",
        kind=SqlBranchKind.LIMIT_OFFSET,
        outcome="truncated",
        sql_fragment="LIMIT 1",
        description="d",
    )
    normal_b = SqlBranch(
        branch_id="n1",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="true",
        sql_fragment="x = 1",
        description="d",
    )
    assert _filter_non_strict((strict_b, normal_b), None) == ((normal_b,), None)
    probe_rollup = SimpleNamespace(
        branches=(
            SimpleNamespace(index=0, branch_id="n1", rollup_key="table_filter:t:c"),
            SimpleNamespace(index=1, branch_id="s1", rollup_key=None),
        )
    )
    assert _strip_rollup_branches(cast(Any, probe_rollup), (normal_b, strict_b), None) == (
        (strict_b,),
        None,
    )

    # 2. Recorder __exit__ when self is absent from _SCOPED_RECORDERS
    rec = SqlCoverageRecorder(SqlCoverageConfig(include_unexecuted_prepared=True, root=Path.cwd()))
    rec.__enter__()
    _SCOPED_RECORDERS.set(())
    rec.__exit__(None, None, None)

    # 3. _relativize_callsite with root=None vs Path
    cs = SqlCallsite(file=str(Path.cwd() / "app.py"), line=10, function="f")
    assert _relativize_callsite(cs, None) is cs
    assert _relativize_callsite(cs, Path.cwd()).file == "app.py"

    # 4. _track_prepared_exec + _collect_unexecuted_prepared (bad callsite & already-executed skip)
    def_cs = SqlCallsite(
        file=str(Path(__file__).resolve()), line=42, function="fn", is_definition=True
    )
    pend = _PendingProbe(
        probe=None,
        shape_hash="sh_prep",
        sql="SELECT 1",
        op_tag=None,
        targets=(),
        extras=_PendingExtras(param_names=("p",), def_callsite=def_cs),
    )
    rec._track_prepared_exec(pend)
    fake_pq_bad = SimpleNamespace(_cov_def_callsite=("only_one",))
    fake_pq_exec = SimpleNamespace(
        _cov_def_callsite=(str(Path(__file__).resolve()), 42, "fn"),
        param_names=("p",),
    )
    monkeypatch.setattr(
        "pgdorm.runtime._sql_cov._recorder.registered_prepared_queries",
        lambda: (fake_pq_bad, fake_pq_exec),
    )
    assert rec._collect_unexecuted_prepared() == []

    # 5. _record_saturated_exec with missing rollup entry
    ent = _MutableQueryEntry(
        _EntryMeta(
            shape_hash="sh_sat", sql="SELECT 1", op_tag=None, branches=(), unprobeable_reason=None
        )
    )
    ent.rollup_hashes.append("absent_rollup")
    rec._entries["sh_sat"] = ent
    sat_pend = _PendingProbe(
        probe=None, shape_hash="sh_sat", sql="SELECT 1", op_tag=None, targets=()
    )
    rec._record_saturated_exec(sat_pend, ())
    assert ent.executions == 1

    # 6. _table_def_callsite wrong tuple length & capture_callsite fallback path
    assert (
        _table_def_callsite(
            cast(
                Any,
                SimpleNamespace(
                    __name__="T",
                    __pg_meta__=TableInfo(source_location=("only_one",)),  # ty: ignore[invalid-argument-type]
                ),
            )
        )
        is None
    )
    pkg_root = Path(pgd.__file__).parent
    f_internal2 = SimpleNamespace(
        f_code=SimpleNamespace(co_filename=str(pkg_root / "enums.py"), co_name="p2"),
        f_lineno=20,
        f_back=None,
    )
    f_internal1 = SimpleNamespace(
        f_code=SimpleNamespace(co_filename=str(pkg_root / "enums.py"), co_name="p1"),
        f_lineno=10,
        f_back=f_internal2,
    )
    f_synthetic = SimpleNamespace(
        f_code=SimpleNamespace(co_filename="<string>", co_name="<module>"),
        f_lineno=1,
        f_back=f_internal1,
    )
    with monkeypatch.context() as mp:
        mp.setattr(sys, "_getframe", lambda _depth=0: f_synthetic)
        fb = capture_callsite()
    assert fb is not None
    assert fb.function == "p1"


def test_insert_volatile_safety_for_mapping_create_and_overrides() -> None:
    from tests.test_support.dorm import Guest

    safety_mod = importlib.import_module("pgdorm.query._compile._coverage_safety")
    ext_mod = importlib.import_module("pgdorm.query._compile._coverage_extract")
    check_probe_safety = safety_mod.check_probe_safety

    cv = pgd.func.currval("seq_x")
    ins_map = pgd.insert(Guest).values(email="a@b.c", first_name=cv, last_name="L")
    assert check_probe_safety(ins_map) == "volatile_function:currval"
    probe = ext_mod.inspect_compiled_coverage(pgd.compile(ins_map), {})
    assert probe.unprobeable_reason == "volatile_function:currval"

    ins_dto = pgd.insert(pgd.Create(Guest, email="a@b.c", first_name=cv, last_name="L"))
    assert check_probe_safety(ins_dto) == "volatile_function:currval"

    ins_ov = pgd.insert(Guest).values(
        Guest(email="a@b.c", first_name="F", last_name="L"), first_name=cv
    )
    assert check_probe_safety(ins_ov) == "volatile_function:currval"

    assert (
        check_probe_safety(pgd.insert(Guest).values(email="a@b.c", first_name="F", last_name="L"))
        is None
    )
    assert (
        check_probe_safety(
            pgd.insert(pgd.Create(Guest, email="a@b.c", first_name="F", last_name="L"))
        )
        is None
    )
    shortcuts_path = str(Path(pgd.__file__).parent / "runtime" / "_primitives" / "_shortcuts.py")
    assert (
        _extract_def_callsite(SimpleNamespace(_cov_def_callsite=(shortcuts_path, 230, "fn")))
        is None
    )

    gb_expr = pgd.coalesce(Guest.country, "XX")
    q_gb_used = (
        pgd.select(Guest).group_by(gb_expr).having(gb_expr != "ZZ").columns(gb_expr, pgd.count())
    )
    p_gb_used = ext_mod.inspect_compiled_coverage(pgd.compile(q_gb_used), {})
    assert p_gb_used.probe_sql is not None
    assert "_cov_pre" in p_gb_used.probe_sql
    q_gb_unused = (
        pgd.select(Guest)
        .group_by(gb_expr)
        .columns(gb_expr, pgd.coalesce(pgd.sum(Guest.peanut_points), pgd.lit(0)))
    )
    p_gb_unused = ext_mod.inspect_compiled_coverage(pgd.compile(q_gb_unused), {})
    assert p_gb_unused.probe_sql is not None
    assert "_cov_pre" not in p_gb_unused.probe_sql

    # Semi-anti join safety checks propagate volatile predicates and clear safe joins
    from tests.test_support.dorm import Dormitory, Room

    sa_unsafe = pgd.select(Dormitory).semi_join(Room, where=Room.floor == cv)
    assert check_probe_safety(sa_unsafe) == "volatile_function:currval"
    sa_safe = pgd.select(Dormitory).semi_join(Room, where=Room.floor > 0)
    assert check_probe_safety(sa_safe) is None

    # RLS coverage helper filters out policies without using_expr and marks allowed_cnt==0 unhit
    rls_mod = importlib.import_module("pgdorm.testing._rls_cov")
    pol_no_using = SimpleNamespace(name="p_insert_only", using_expr=None, roles=("app_user",))
    pol_with_using = SimpleNamespace(
        name="p_select", using_expr=object(), using_sql="dormitory_id = 1", roles=("app_user",)
    )
    fake_tbl = SimpleNamespace(
        __pg_meta__=SimpleNamespace(resolved_policies=(pol_no_using, pol_with_using))
    )
    matched_pols = rls_mod._matching_using_policies(
        cast(Any, fake_tbl), cast(Any, SimpleNamespace(name="app_user")), None
    )
    assert [p.name for p in matched_pols] == ["p_select"]

    q_cov_zero, missing_zero = rls_mod._build_policy_coverage(
        cast(Any, pol_with_using), "ops.room", (), allowed_cnt=0, filtered_cnt=2
    )
    assert q_cov_zero.hit_mask == 0b10
    assert q_cov_zero.hit_counts == (0, 1)
    assert missing_zero == ["ops.room.p_select: missing `allowed` row"]

    # _build_null_context caches hashable tuple specs and falls back on unhashable inner lists
    hashable_spec = SimpleNamespace(
        not_null_cols=(("public.t", ("a",)),),
        range_cols=(),
        safe_functions=(("Lower", True),),
        strict=False,
        shortcut_dml=False,
    )
    ctx_a, sf_a, _ = ext_mod._build_null_context(hashable_spec)
    ctx_b, sf_b, _ = ext_mod._build_null_context(hashable_spec)
    assert ctx_a is ctx_b
    assert sf_a == frozenset({"lower"})
    assert sf_a is sf_b
    unhashable_spec = SimpleNamespace(
        not_null_cols=(("public.t", ["a"]),),
        range_cols=(),
        safe_functions=(("Upper", True),),
        strict=True,
        shortcut_dml=False,
    )
    ctx_u, sf_u, strict_u = ext_mod._build_null_context(unhashable_spec)
    assert ctx_u.not_null_cols == {"public.t": frozenset({"a"})}
    assert sf_u == frozenset({"upper"})
    assert strict_u is True
    list_spec = SimpleNamespace(
        not_null_cols=[("public.t", ("b",))],
        range_cols=[],
        safe_functions=[],
        strict=False,
        shortcut_dml=False,
    )
    ctx_l, sf_l, strict_l = ext_mod._build_null_context(list_spec)
    assert ctx_l.not_null_cols == {"public.t": frozenset({"b"})}
    assert sf_l == frozenset()
    assert strict_l is False


def test_classify_co_filename_handles_relative_paths_across_chdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    d1 = tmp_path / "dir_a"
    d2 = tmp_path / "dir_b"
    d1.mkdir()
    d2.mkdir()
    f1 = d1 / "app.py"
    f2 = d2 / "app.py"
    f1.write_text("# a\n")
    f2.write_text("# b\n")

    monkeypatch.chdir(d1)
    _, _, r1 = rec_mod._classify_frame_file("app.py")
    monkeypatch.chdir(d2)
    _, _, r2 = rec_mod._classify_frame_file("app.py")
    assert Path(r1) == f1.resolve()
    assert Path(r2) == f2.resolve()
    assert r1 != r2
