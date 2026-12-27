import importlib
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.enums import SqlBranchKind
from pgdorm.model import TableInfo
from pgdorm.query import prepare
from pgdorm.query._internal import BranchSpec, compile_statement
from pgdorm.runtime import SqlCoverageRecorder
from pgdorm.testing import SqlCoverageConfig, discover_queries, sql_coverage
from tests.test_support.dorm import (
    Guest,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


def test_coverage_helper_edge_cases_and_discover_fallbacks(tmp_path: Path) -> None:
    import asyncio
    import sys
    from types import SimpleNamespace
    from typing import Any, cast

    import _variants as variants_mod
    from tests.test_support.model_fixtures import RangeOnlyBooking, ScheduleBooking

    rec_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    run_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")
    cov_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
    cat_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
    sch_mod: Any = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov_schema")
    rls_mod: Any = importlib.import_module("pgdorm.testing._rls_cov")

    # 1. _sql_cov helper edges: _table_def_callsite, _rollup_table_from_key,
    #    _normalize_rollup_specs, _fold_rollup_hits, _collect_unexecuted_prepared dedup,
    #    _record_saturated_exec missing entry, _record_rollup_groups empty, finish_probe.
    loc_cls = type(
        "LocTbl",
        (),
        {"__pg_meta__": TableInfo(source_location=("src/t.py", 7, "LocTbl"))},  # ty: ignore[invalid-argument-type]
    )
    loc_cs = rec_mod._table_def_callsite(loc_cls)
    assert loc_cs is not None
    assert loc_cs.line == 7
    dyn_cls = type(
        "DynTbl",
        (),
        {
            "__pg_meta__": TableInfo(
                resolved_checks=(SimpleNamespace(enforced=True, expr="x > 0"),),  # ty: ignore[invalid-argument-type]
            ),
        },
    )
    assert rec_mod._table_def_callsite(dyn_cls) is None
    assert run_mod._match_schema_targets((SqlCoverageRecorder(),), dyn_cls, "INSERT") == ()
    assert cov_mod._rollup_table_from_key("nocolon", {}) is None

    fake_specs = [
        BranchSpec(
            index=0,
            branch_id="b0",
            kind="where_clause",
            outcome="kept",
            sql_fragment="x = 1",
            description="wc",
            decision_id=0,
        ),
        BranchSpec(
            index=1,
            branch_id="b1",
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

    dup_a = prepare(lambda n: pgd.select(Guest).where(Guest.peanut_points > n).tag("dup.prep"))
    dup_b = prepare(lambda n: pgd.select(Guest).where(Guest.peanut_points > n).tag("dup.prep"))
    this_file = str(Path(__file__).resolve())
    with sql_coverage(
        SqlCoverageConfig(sources=(this_file,), include_unexecuted_prepared=True)
    ) as cov_dup:
        pass
    assert sum(1 for q in cov_dup.report().queries if q.op_tag == "dup.prep") == 1
    with sql_coverage(
        SqlCoverageConfig(sources=(str(tmp_path / "other.py"),), include_unexecuted_prepared=True)
    ) as cov_miss:
        pass
    assert cov_miss.report().queries == ()
    del dup_a, dup_b

    with SqlCoverageRecorder.pause():
        assert run_mod._active_recorders() == ()

    rec = SqlCoverageRecorder()
    sat_main = rec_mod._MutableQueryEntry(
        rec_mod._EntryMeta(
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
    run_mod.finish_probe_if_completed(pending)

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

    compiled_unknown = compile_statement(
        pgd.select(Guest).where(pgd.func("custom_scalar_fn", Guest.peanut_points) > 0)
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
            _ErrRust(), ScheduleBooking, search_path=None, record_rollup=_rec_cb
        )
        await sch_mod._probe_generated_columns(
            _ErrRust(), variants_mod.Step2.Room, search_path=None, record_rollup=_rec_cb
        )

    asyncio.run(_run_async_checks())

    # 3. _sql_cov_schema edges: unenforced check, non-partial exclude, mismatched exclusion,
    #    and non-writing policy outcomes.
    fake_tbl = SimpleNamespace(
        __pg_meta__=TableInfo(
            schema="public",
            table="fake",
            resolved_checks=(  # ty: ignore[invalid-argument-type]
                SimpleNamespace(enforced=False, expr=None, name="ck", expr_sql="x"),
            ),
            resolved_excludes=(  # ty: ignore[invalid-argument-type]
                SimpleNamespace(where_expr=None, where_sql=None, name="ex_full"),
                SimpleNamespace(
                    where_expr=Guest.peanut_points > 0, where_sql="x > 0", name="ex_part"
                ),
            ),
            resolved_policies=(  # ty: ignore[invalid-argument-type]
                SimpleNamespace(
                    name="pol_ins",
                    cmd=pgd.enums.PolicyCmd.INSERT,
                    roles=("app",),
                    with_check_expr=Guest.peanut_points > 0,
                    with_check_sql="x > 0",
                ),
            ),
        ),
    )
    sch_mod._record_check_outcomes(
        fake_tbl, "fake", wrote_rows=True, exc=None, record_rollup=_rec_cb
    )
    sch_mod._record_exclude_violation(
        fake_tbl, "fake", SimpleNamespace(constraint_name="other_ex"), _rec_cb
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
import pgdorm as pgd
from pgdorm.typing import Select
from tests.test_support.dorm import Guest

def unannotated():
    return pgd.select(Guest)

def with_default(limit: int = 5) -> Select[Guest]:
    return pgd.select(Guest).limit(limit).tag("disc.default")

def returns_none() -> Select[Guest]:
    return None

def bad_annotate() -> Select[Guest]:
    return pgd.select(Guest)

def _boom(_fmt: int) -> dict[str, object]:
    raise NameError("broken")

bad_annotate.__annotate__ = _boom

def bad_sig() -> Select[Guest]:
    return pgd.select(Guest)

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

    # 6. _table_def_callsite marks returned SqlCallsite with is_definition=True.
    rec_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    def_cs = rec_mod._table_def_callsite(Guest)
    assert def_cs is not None
    assert def_cs.is_definition is True
