import gc
import importlib
import sys
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.enums import SqlBranchKind
from pgdorm.query import prepare
from pgdorm.query._internal import registered_prepared_queries
from pgdorm.runtime import SqlCallsite, SqlCoverageReport
from pgdorm.testing import SqlCoverageConfig, discover_queries, inspect_coverage, sql_coverage
from tests.test_support.dorm import Booking, Guest
from tests.test_support.sql_cov_helpers import make_branch, make_query

pytestmark = pytest.mark.unit


def test_prepared_query_weak_registry_unexecuted_injection_and_xdist_dedup(
    tmp_path: Path,
) -> None:
    ephemeral = prepare(lambda c: pgd.select(Guest).where(Guest.country == c).tag("prep.ephemeral"))
    assert ephemeral in registered_prepared_queries()
    del ephemeral
    gc.collect()
    assert all(
        q._template(search_path=None).op_tag != "prep.ephemeral"
        for q in registered_prepared_queries()
    )

    dead_q = prepare(
        lambda pts: pgd.select(Guest).where(Guest.peanut_points > pts).tag("prep.dead")
    )
    this_file = str(Path(__file__).resolve())
    with sql_coverage(
        SqlCoverageConfig(sources=(this_file,), include_unexecuted_prepared=True)
    ) as cov_dead:
        pass
    dead_entries = [q for q in cov_dead.report().queries if q.op_tag == "prep.dead"]
    assert len(dead_entries) == 1
    d0 = dead_entries[0]
    assert (d0.executions, d0.covered_count, d0.total_count, d0.param_names) == (0, 0, 2, ("pts",))

    with sql_coverage(SqlCoverageConfig(sources=(this_file,))) as cov_off:
        pass
    assert all(q.op_tag != "prep.dead" for q in cov_off.report().queries)

    def_cs = SqlCallsite(
        file=Path("app/queries.py"), line=15, function="<module>", is_definition=True
    )
    pair = (make_branch(0, outcome="true"), make_branch(1, outcome="false"))
    sql_base = "SELECT * FROM guest WHERE peanut_points > $1"
    w0 = SqlCoverageReport(
        queries=(
            make_query(
                "a" * 16,
                sql_base,
                op_tag="prep.xdist",
                callsites=(def_cs,),
                branches=pair,
                executions=0,
                param_names=("pts",),
            ),
        )
    )
    w1 = SqlCoverageReport(
        queries=(
            make_query(
                "b" * 16,
                'SELECT * FROM "t_1234567890ab".guest WHERE peanut_points > $1',
                op_tag="prep.xdist",
                callsites=(def_cs,),
                branches=pair,
                hit_mask=0b11,
                hit_counts=(2, 1),
                executions=3,
                param_names=("pts",),
            ),
        )
    )
    merged = SqlCoverageReport.from_json(w0.to_json()).merge(
        SqlCoverageReport.from_json(w1.to_json())
    )
    assert len(merged.queries) == 1
    assert (merged.queries[0].shape_hash, merged.queries[0].executions) == ("b" * 16, 3)
    assert merged.coverage_pct == pytest.approx(100.0)

    no_def = SqlCoverageReport(
        queries=(make_query("c" * 16, sql_base, branches=pair, executions=0, param_names=("pts",)),)
    )
    assert len(merged.merge(no_def).queries) == 2

    semi_cov = inspect_coverage(
        pgd.select(Guest).semi_join(Booking, where=Booking.reference_code != "")
    )
    assert any(b.kind is SqlBranchKind.WHERE_PREDICATE for b in semi_cov.branches)
    cs_mod = importlib.import_module("pgdorm.query._compile._compile_joins")
    tagged_sub = cs_mod._tag_expr(pgd.exists(pgd.select(Guest)), "default_filter", "guest")
    assert isinstance(tagged_sub, cs_mod._SubqueryCarrierExpr)
    assert tagged_sub._recompile(None) is not None

    pkg_dir = tmp_path / "sample_qpkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "queries.py").write_text(
        "import pgdorm as pgd\n"
        "from pgdorm.typing import Select\n"
        "from tests.test_support.dorm import Guest\n"
        "Q_PREP = pgd.prepare(\n"
        '    lambda c: pgd.select(Guest).where(Guest.country == c).tag("disc.prep")\n'
        ")\n"
        'Q_STMT = pgd.select(Guest).where(Guest.peanut_points > 0).tag("disc.stmt")\n'
        "def build_vip() -> Select[Guest]:\n"
        '    return pgd.select(Guest).where(Guest.peanut_points >= 100).tag("disc.builder")\n'
        "def needs_arg(x: int) -> Select[Guest]:\n"
        "    return pgd.select(Guest).where(Guest.peanut_points > x)\n"
        "def non_query() -> int: return 42\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        assert len(discover_queries("sample_qpkg")) == 3
        with pytest.raises(TypeError, match="module or dotted module name"):
            discover_queries(123)  # ty: ignore[invalid-argument-type]
    finally:
        sys.path.remove(str(tmp_path))
        for mod_name in [
            m for m in sys.modules if m == "sample_qpkg" or m.startswith("sample_qpkg.")
        ]:
            sys.modules.pop(mod_name, None)
    del dead_q
