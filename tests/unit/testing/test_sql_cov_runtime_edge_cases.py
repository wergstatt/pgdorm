"""Unit tests for edge cases in `pgdorm.runtime._sql_cov` internals."""

import importlib
import importlib.machinery
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import pgdorm as pgd
from pgdorm.enums import PolicyCmd, SqlBranchKind
from pgdorm.model import TableInfo
from pgdorm.runtime import SqlCallsite, SqlCoverageConfig, SqlCoverageRecorder
from tests.test_support.dorm import Dormitory, Guest, Room
from tests.test_support.sql_cov_helpers import make_branch

_codec = importlib.import_module("pgdorm.runtime._sql_cov._payload_codec")
_runner = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")
_rec_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
_sch_mod = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov_schema")


def _meta_tbl(name: str, **meta: Any) -> type[object]:
    return type(name, (), {"__pg_meta__": TableInfo(**meta)})


def _entry(shape_hash: str, *, sql: str = "SELECT 1", branches: tuple[Any, ...] = ()) -> Any:
    return _rec_mod._MutableQueryEntry(
        _rec_mod._EntryMeta(
            shape_hash=shape_hash, sql=sql, op_tag=None, branches=branches, unprobeable_reason=None
        )
    )


@pytest.mark.parametrize(
    ("fn", "arg", "match"),
    [
        (_codec._parse_callsites, "bad", "Expected list for 'callsites'"),
        (_codec._parse_callsites, ["bad"], "Expected object inside 'callsites'"),
        (_codec._parse_branches, "bad", "Expected list for 'branches'"),
        (_codec._parse_branches, ["bad"], "Expected object inside 'branches'"),
    ],
)
def test_payload_codec_validation_errors(fn: Any, arg: object, match: str) -> None:
    with pytest.raises(TypeError, match=match):
        fn(arg)
    assert _codec._parse_str_list(None, "probe_errors") == ()


def test_sql_cov_config_and_source_helpers(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="sequence of strings, got int"):
        _cov_mod._validate_str_seq(42, "sources")

    spec_pkg = importlib.machinery.ModuleSpec("fake_pkg", None, is_package=True)
    spec_pkg.submodule_search_locations = [str(tmp_path / "nope")]
    spec_mod = importlib.machinery.ModuleSpec("fake_mod", None, origin=str(tmp_path / "missing.py"))
    assert _cov_mod._spec_to_root(spec_pkg) is None
    assert _cov_mod._spec_to_root(spec_mod) is None
    assert _cov_mod._matches_omit(Path("/outside/other.py"), ("*other.py",), tmp_path) is True
    assert _cov_mod._matches_omit(Path("relative/file.py"), ("relative/*",), tmp_path) is True

    tbl_obj = type("DummyTbl", (), {})
    assert (
        _cov_mod._rollup_table_from_key("table_filter:s.my_tbl:chk", {"my_tbl": tbl_obj}) is tbl_obj
    )
    assert (
        _cov_mod._rollup_table_from_key("table_filter:s.missing:chk", {"my_tbl": tbl_obj}) is None
    )


async def test_sql_cov_catalog_edge_cases() -> None:
    _cov_mod._POOL_SAFE_FUNCS.clear()
    by_name: dict[str, set[str]] = {}
    unsafe: set[str] = set()
    _cov_mod._classify_proc_row((123, "fn", "i", False, "f"), frozenset(), by_name, unsafe)
    assert not by_name
    assert not unsafe

    no_unk = SimpleNamespace(has_unknown_functions=lambda: False)
    assert _cov_mod._needs_catalog_lookup(no_unk) is False

    class _Engine:
        pool_id = 99991

        async def execute_compiled_silent(self, _c: object) -> tuple[list[object], int | None]:
            return ([], None)

    assert (
        await _cov_mod.ensure_safe_functions(cast(Any, _Engine()), no_unk, search_path="public")
        == ()
    )
    _cov_mod._cache_put((99991, "public"), (("fn1", "scalar"),))
    _cov_mod._cache_put((99991, "public"), (("fn2", "scalar"),))
    _cov_mod._POOL_SAFE_FUNCS.clear()


def test_sql_cov_schema_edge_cases() -> None:
    assert _sch_mod.cols_for_tables([_meta_tbl("Nameless", table="")], lambda _t: ("a",)) == ()
    recorded: list[object] = []

    def _rec(tbl: type[object], rkey: str, branches: tuple[Any, ...], hits: list[bool]) -> None:
        recorded.append((tbl, rkey, branches, hits))

    tbl_ex = _meta_tbl(
        "ExTbl",
        resolved_excludes=(SimpleNamespace(name="ex_no_where", where_expr=None, where_sql=None),),
    )
    _sch_mod._record_exclude_violation(tbl_ex, "s.t", SimpleNamespace(constraint_name=None), _rec)
    _sch_mod._record_exclude_violation(
        tbl_ex, "s.t", SimpleNamespace(constraint_name="ex_no_where"), _rec
    )
    assert _sch_mod._policy_matches_verb(PolicyCmd.ALL, "INSERT") is True
    assert _sch_mod._policy_matches_verb("ALL", "UPDATE") is True

    tbl_pol = _meta_tbl(
        "PolTbl",
        resolved_policies=(
            SimpleNamespace(
                name="p_other_role",
                cmd=PolicyCmd.INSERT,
                roles=("other_role",),
                with_check_expr=object(),
                with_check_sql="true",
            ),
        ),
    )
    _sch_mod._record_policy_with_check(
        tbl_pol,
        "s.t",
        dml_verb="INSERT",
        active_role="app_role",
        wrote_rows=True,
        exc=None,
        record_rollup=_rec,
    )
    non_bool = _meta_tbl(
        "GenTbl", generated=(SimpleNamespace(col=SimpleNamespace(pg_type="text", name="x")),)
    )
    assert recorded == []
    assert _sch_mod._bool_generated_cols(non_bool) == []


def test_probe_runner_and_recorder_edge_cases() -> None:
    bad_cs: Any = SimpleNamespace(_cov_def_callsite=(1, "bad", 3))
    bad_pn: Any = SimpleNamespace(param_names=["a", "b"])
    assert _runner._extract_def_callsite(bad_cs) is None
    assert _runner._extract_param_names(bad_pn) == ("a", "b")
    rt: dict[str, type[object]] = {}
    _runner._register_rollup_tables(rt, [_meta_tbl("NoName", table="")])
    assert rt == {}
    assert _runner._is_shortcut_dml_call() is False
    assert _runner._select_tables_of(pgd.prepare(lambda: pgd.select(Dormitory))) == [Dormitory]
    assert _runner._dml_match_hit("unknown_outcome", 1) is False

    live_p = _cov_mod._PendingProbe(
        probe=None,
        shape_hash="h1",
        sql="SELECT 1",
        op_tag=None,
        targets=(),
        extras=_cov_mod._PendingExtras(),
    )
    _runner.finish_probe(live_p, hits=[True])
    assert live_p.completed is True

    b1 = make_branch(1, sql_fragment="x = 1", description="d")
    assert _rec_mod._filter_non_strict((b1,), [True]) == ((b1,), [True])
    probe_no_rollup = SimpleNamespace(
        branches=(SimpleNamespace(index=0, branch_id="b1", rollup_key=None),)
    )
    assert _rec_mod._strip_rollup_branches(cast(Any, probe_no_rollup), (b1,), [True]) == (
        (b1,),
        [True],
    )

    r1 = SqlCoverageRecorder(SqlCoverageConfig(include_unexecuted_prepared=True))
    r2 = SqlCoverageRecorder(SqlCoverageConfig())
    r1.__enter__()
    r2.__enter__()
    r1.__exit__(None, None, None)
    r2.__exit__(None, None, None)

    ent = _entry("sh1", branches=(b1,))
    ent.record(op_tag=None, callsites=(), hits=[True], probe_error=None, count_execution=False)
    assert ent.executions == 0
    ent.record(op_tag=None, callsites=(), hits=[True], probe_error=None)
    ent.rollup_hashes.append("missing_rollup")
    r1._entries["sh1"] = ent
    assert r1._is_saturated("sh1") is False
    r_ent = _entry("missing_rollup", sql="-- r", branches=(b1,))
    r_ent.record(op_tag="r", callsites=(), hits=[True], probe_error=None)
    r1._entries["missing_rollup"] = r_ent
    assert r1._is_saturated("sh1") is True
    r1._record_saturated_exec(live_p, ())

    for loc, ok in (
        (("a.py", 3), True),
        (("a.py", 3, "fn"), True),
        ((1, "x"), False),
        (("only_one",), False),
    ):
        res = _rec_mod._table_def_callsite(cast(Any, _meta_tbl("T", source_location=loc)))
        assert (res is not None) is ok
    pkg_dir = Path(pgd.__file__).resolve().parent
    assert _rec_mod._is_plumbing_frame(pkg_dir / "testing" / "_assertions.py") is True
    assert _rec_mod._is_attributable_frame(pkg_dir / "migrate" / "cli.py") is True
    assert _rec_mod._is_attributable_frame(Path("/app/user_app.py")) is True


def test_recorder_and_callsite_fallback_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    strict_b = make_branch(
        0,
        kind=SqlBranchKind.LIMIT_OFFSET,
        outcome="truncated",
        sql_fragment="LIMIT 1",
        description="d",
    )
    normal_b = make_branch(1, sql_fragment="x = 1", description="d")
    assert _rec_mod._filter_non_strict((strict_b, normal_b), None) == ((normal_b,), None)
    probe_rollup = SimpleNamespace(
        branches=(
            SimpleNamespace(index=0, branch_id="b1", rollup_key="table_filter:t:c"),
            SimpleNamespace(index=1, branch_id="b0", rollup_key=None),
        )
    )
    assert _rec_mod._strip_rollup_branches(cast(Any, probe_rollup), (normal_b, strict_b), None) == (
        (strict_b,),
        None,
    )

    rec = SqlCoverageRecorder(SqlCoverageConfig(include_unexecuted_prepared=True, root=Path.cwd()))
    rec.__enter__()
    _cov_mod._SCOPED_RECORDERS.set(())
    rec.__exit__(None, None, None)

    cs = SqlCallsite(file=Path.cwd() / "app.py", line=10, function="f")
    assert _rec_mod._relativize_callsite(cs, None) is cs
    assert _rec_mod._relativize_callsite(cs, Path.cwd()).file == Path("app.py")

    def_cs = SqlCallsite(file=Path(__file__).resolve(), line=42, function="fn", is_definition=True)
    pend = _cov_mod._PendingProbe(
        probe=None,
        shape_hash="sh_prep",
        sql="SELECT 1",
        op_tag=None,
        targets=(),
        extras=_cov_mod._PendingExtras(param_names=("p",), def_callsite=def_cs),
    )
    rec._track_prepared_exec(pend)
    monkeypatch.setattr(
        "pgdorm.runtime._sql_cov._recorder.registered_prepared_queries",
        lambda: (
            SimpleNamespace(_cov_def_callsite=("only_one",)),
            SimpleNamespace(
                _cov_def_callsite=(str(Path(__file__).resolve()), 42, "fn"), param_names=("p",)
            ),
        ),
    )
    assert rec._collect_unexecuted_prepared() == []

    ent = _entry("sh_sat")
    ent.rollup_hashes.append("absent_rollup")
    rec._entries["sh_sat"] = ent
    rec._record_saturated_exec(
        _cov_mod._PendingProbe(
            probe=None, shape_hash="sh_sat", sql="SELECT 1", op_tag=None, targets=()
        ),
        (),
    )
    assert ent.executions == 1

    pkg_root = Path(pgd.__file__).parent
    f2 = SimpleNamespace(
        f_code=SimpleNamespace(co_filename=str(pkg_root / "enums.py"), co_name="p2"),
        f_lineno=20,
        f_back=None,
    )
    f1 = SimpleNamespace(
        f_code=SimpleNamespace(co_filename=str(pkg_root / "enums.py"), co_name="p1"),
        f_lineno=10,
        f_back=f2,
    )
    f0 = SimpleNamespace(
        f_code=SimpleNamespace(co_filename="<string>", co_name="<module>"), f_lineno=1, f_back=f1
    )
    with monkeypatch.context() as mp:
        mp.setattr(sys, "_getframe", lambda _depth=0: f0)
        fb = _rec_mod.capture_callsite()
    assert fb is not None
    assert fb.function == "p1"


def test_insert_volatile_safety_for_mapping_create_and_overrides() -> None:
    safety_mod = importlib.import_module("pgdorm.query._compile._coverage_safety")
    ext_mod = importlib.import_module("pgdorm.query._compile._coverage_extract")
    check_probe_safety = safety_mod.check_probe_safety

    cv = pgd.func.currval("seq_x")
    ins_map = (
        pgd.insert(Guest)
        .values(email="a@b.c", first_name=cv, last_name="L")
        .on_conflict_do_nothing(Guest.email)
    )
    for unsafe_stmt in (
        ins_map,
        pgd.insert(
            pgd.Create(Guest, email="a@b.c", first_name=cv, last_name="L")
        ).on_conflict_do_nothing(Guest.email),
        pgd.insert(Guest)
        .values(Guest(email="a@b.c", first_name="F", last_name="L"), first_name=cv)
        .on_conflict_do_nothing(Guest.email),
        pgd.select(Dormitory).semi_join(Room, where=Room.floor == cv),
    ):
        assert check_probe_safety(unsafe_stmt) == "volatile_function:currval"
    assert (
        ext_mod.inspect_compiled_coverage(pgd.compile(ins_map), {}).unprobeable_reason
        == "volatile_function:currval"
    )
    for safe_stmt in (
        pgd.insert(Guest).values(email="a@b.c", first_name=cv, last_name="L"),
        pgd.insert(Guest).values(email="a@b.c", first_name="F", last_name="L"),
        pgd.insert(pgd.Create(Guest, email="a@b.c", first_name="F", last_name="L")),
        pgd.select(Dormitory).semi_join(Room, where=Room.floor > 0),
    ):
        assert check_probe_safety(safe_stmt) is None

    shortcuts_path = str(Path(pgd.__file__).parent / "runtime" / "_primitives" / "_shortcuts.py")
    assert (
        _runner._extract_def_callsite(
            cast(Any, SimpleNamespace(_cov_def_callsite=(shortcuts_path, 230, "fn")))
        )
        is None
    )

    gb_expr = pgd.fn.coalesce(Guest.country, "XX")
    q_used = (
        pgd.select(Guest).group_by(gb_expr).having(gb_expr != "ZZ").columns(gb_expr, pgd.fn.count())
    )
    q_unused = (
        pgd.select(Guest)
        .group_by(gb_expr)
        .columns(gb_expr, pgd.fn.coalesce(pgd.fn.sum(Guest.peanut_points), pgd.lit(0)))
    )
    assert "_cov_pre" in (
        ext_mod.inspect_compiled_coverage(pgd.compile(q_used), {}).probe_sql or ""
    )
    assert "_cov_pre" not in (
        ext_mod.inspect_compiled_coverage(pgd.compile(q_unused), {}).probe_sql or ""
    )

    rls_mod = importlib.import_module("pgdorm.testing._rls_cov")
    pol_with_using = SimpleNamespace(
        name="p_select",
        using_expr=object(),
        using_delegate=None,
        using_sql="dormitory_id = 1",
        roles=("app_user",),
    )
    fake_tbl = SimpleNamespace(
        __pg_meta__=SimpleNamespace(
            resolved_policies=(
                SimpleNamespace(
                    name="p_insert_only",
                    using_expr=None,
                    using_delegate=None,
                    using_sql=None,
                    roles=("app_user",),
                ),
                pol_with_using,
            )
        )
    )
    assert [
        p.name
        for p in rls_mod._matching_using_policies(
            cast(Any, fake_tbl), cast(Any, SimpleNamespace(name="app_user")), None
        )
    ] == ["p_select"]
    q_cov_zero, missing_zero = rls_mod._build_policy_coverage(
        cast(Any, pol_with_using), "ops.room", (), allowed_cnt=0, filtered_cnt=2
    )
    assert (q_cov_zero.hit_mask, q_cov_zero.hit_counts, missing_zero) == (
        0b10,
        (0, 1),
        ["ops.room.p_select: missing `allowed` row"],
    )

    h_spec = SimpleNamespace(
        not_null_cols=(("public.t", ("a",)),),
        range_cols=(),
        safe_functions=(("Lower", True),),
        strict=False,
        shortcut_dml=False,
    )
    ctx_a, sf_a, _ = ext_mod._build_null_context(h_spec)
    ctx_b, sf_b, _ = ext_mod._build_null_context(h_spec)
    assert ctx_a is ctx_b
    assert sf_a is sf_b
    assert sf_a == frozenset({"lower"})
    u_spec = SimpleNamespace(
        not_null_cols=(("public.t", ["a"]),),
        range_cols=(),
        safe_functions=(("Upper", True),),
        strict=True,
        shortcut_dml=False,
    )
    ctx_u, sf_u, strict_u = ext_mod._build_null_context(u_spec)
    assert (ctx_u.not_null_cols, sf_u, strict_u) == (
        {"public.t": frozenset({"a"})},
        frozenset({"upper"}),
        True,
    )
    l_spec = SimpleNamespace(
        not_null_cols=[("public.t", ("b",))],
        range_cols=[],
        safe_functions=[],
        strict=False,
        shortcut_dml=False,
    )
    ctx_l, sf_l, strict_l = ext_mod._build_null_context(l_spec)
    assert (ctx_l.not_null_cols, sf_l, strict_l) == (
        {"public.t": frozenset({"b"})},
        frozenset(),
        False,
    )


def test_classify_co_filename_handles_relative_paths_across_chdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved = []
    for name in ("dir_a", "dir_b"):
        d = tmp_path / name
        d.mkdir()
        f = d / "app.py"
        f.write_text(f"# {name}\n")
        monkeypatch.chdir(d)
        _, _, r = _rec_mod._classify_frame_file("app.py")
        assert Path(r) == f.resolve()
        resolved.append(r)
    assert resolved[0] != resolved[1]
