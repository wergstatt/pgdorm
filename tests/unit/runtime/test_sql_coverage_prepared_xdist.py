import importlib
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.enums import SqlBranchKind
from pgdorm.query import prepare
from pgdorm.query._internal import registered_prepared_queries
from pgdorm.runtime import (
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm.testing import SqlCoverageConfig, discover_queries, inspect_coverage, sql_coverage
from tests.test_support.dorm import Booking, Guest
from tests.unit.runtime._sql_cov_helpers import make_branch

pytestmark = pytest.mark.unit


def test_prepared_query_weak_registry_unexecuted_injection_and_xdist_dedup(
    tmp_path: Path,
) -> None:
    import gc
    import sys

    # 1. WeakSet registration & GC cleanup.
    ephemeral = prepare(lambda c: pgd.select(Guest).where(Guest.country == c).tag("prep.ephemeral"))
    assert ephemeral in registered_prepared_queries()
    del ephemeral
    gc.collect()
    assert all(
        q._template(search_path=None).op_tag != "prep.ephemeral"
        for q in registered_prepared_queries()
    )

    # 2. Unexecuted PreparedQuery injected when include_unexecuted_prepared=True & matching sources.
    dead_q = prepare(
        lambda pts: pgd.select(Guest).where(Guest.peanut_points > pts).tag("prep.dead")
    )
    this_file = str(Path(__file__).resolve())
    with sql_coverage(
        SqlCoverageConfig(sources=(this_file,), include_unexecuted_prepared=True)
    ) as cov_dead:
        pass
    rep_dead = cov_dead.report()
    dead_entries = [q for q in rep_dead.queries if q.op_tag == "prep.dead"]
    assert len(dead_entries) == 1
    assert dead_entries[0].executions == 0
    assert dead_entries[0].covered_count == 0
    assert dead_entries[0].total_count == 2
    assert dead_entries[0].param_names == ("pts",)

    # Default include_unexecuted_prepared=False does not inject unexecuted PreparedQueries.
    with sql_coverage(SqlCoverageConfig(sources=(this_file,))) as cov_off:
        pass
    assert all(q.op_tag != "prep.dead" for q in cov_off.report().queries)

    # 3. Xdist merge drops 0-exec duplicate with different shape_hash by (def_callsite, params).
    def_cs = SqlCallsite(file="app/queries.py", line=15, function="<module>", is_definition=True)
    b0 = make_branch(0, outcome="true")
    b1 = make_branch(1, outcome="false")
    w0_unexec = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="aaaaaaaaaaaaaaaa",
                sql="SELECT * FROM guest WHERE peanut_points > $1",
                op_tag="prep.xdist",
                callsites=(def_cs,),
                branches=(b0, b1),
                hit_mask=0,
                hit_counts=(0, 0),
                executions=0,
                param_names=("pts",),
            ),
        )
    )
    w1_exec = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="bbbbbbbbbbbbbbbb",
                sql='SELECT * FROM "t_1234567890ab".guest WHERE peanut_points > $1',
                op_tag="prep.xdist",
                callsites=(def_cs,),
                branches=(b0, b1),
                hit_mask=0b11,
                hit_counts=(2, 1),
                executions=3,
                param_names=("pts",),
            ),
        )
    )
    merged = SqlCoverageReport.from_json(w0_unexec.to_json()).merge(
        SqlCoverageReport.from_json(w1_exec.to_json())
    )
    assert len(merged.queries) == 1
    assert merged.queries[0].shape_hash == "bbbbbbbbbbbbbbbb"
    assert merged.queries[0].executions == 3
    assert merged.coverage_pct == pytest.approx(100.0)

    # Prepared entry without a definition callsite is kept without collapsing.
    no_def = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="cccccccccccccccc",
                sql="SELECT * FROM guest WHERE peanut_points > $1",
                callsites=(),
                branches=(b0, b1),
                hit_mask=0,
                hit_counts=(0, 0),
                executions=0,
                param_names=("pts",),
            ),
        )
    )
    assert len(merged.merge(no_def).queries) == 2

    # Exercise semi_join(where=...) and subquery-carrying default filter tagging.
    semi_where = pgd.select(Guest).semi_join(Booking, where=Booking.reference_code != "")
    semi_cov = inspect_coverage(semi_where)
    assert any(b.kind is SqlBranchKind.WHERE_PREDICATE for b in semi_cov.branches)
    cs_mod = importlib.import_module("pgdorm.query._compile._compile_joins")
    sub_expr = pgd.exists(pgd.select(Guest))
    tagged_sub = cs_mod._tag_expr(sub_expr, "default_filter", "guest")
    assert isinstance(tagged_sub, cs_mod._SubqueryCarrierExpr)
    assert tagged_sub._recompile(None) is not None

    # 4. discover_queries() discovers module-level PreparedQuery, Executable, & zero-arg builders.
    pkg_dir = tmp_path / "sample_qpkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "queries.py").write_text(
        """
import pgdorm as pgd
from pgdorm.typing import Select
from tests.test_support.dorm import Guest

Q_PREP = pgd.prepare(lambda c: pgd.select(Guest).where(Guest.country == c).tag("disc.prep"))
Q_STMT = pgd.select(Guest).where(Guest.peanut_points > 0).tag("disc.stmt")

def build_vip() -> Select[Guest]:
    return pgd.select(Guest).where(Guest.peanut_points >= 100).tag("disc.builder")

def needs_arg(x: int) -> Select[Guest]:
    return pgd.select(Guest).where(Guest.peanut_points > x)

def non_query() -> int:
    return 42
""",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        discovered = discover_queries("sample_qpkg")
        assert len(discovered) == 3
        with pytest.raises(TypeError, match="module or dotted module name"):
            discover_queries(123)  # ty: ignore[invalid-argument-type]
    finally:
        sys.path.remove(str(tmp_path))
        for mod_name in list(sys.modules):
            if mod_name == "sample_qpkg" or mod_name.startswith("sample_qpkg."):
                sys.modules.pop(mod_name, None)
    del dead_q
