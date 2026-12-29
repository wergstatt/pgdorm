from pathlib import Path

from _compat import frozendict
from archmap.local_tables import count_local_tables
from archmap.metrics import (
    MIN_TYPING_CASTS_CAP,
    Budget,
    BudgetLimits,
    ScalarMetrics,
    collect_scalar_limits,
    load_budget,
    package_line_counts,
    package_line_violations,
    render_budget,
    round_package_cap,
    scalar_limit_violations,
)


def test_counts_tables_subtypes_and_local_bases() -> None:
    src = """
import pgdorm as pgd
from tests.test_support.dorm import Task

class Wing(pgd.Table):
    wing_id: pgd.Col[int] = pgd.pk()

class Annex(Wing, joined=True):
    pass

class Kind(pgd.TypeTable):
    A = 1

class Chore(Task, joined=True):
    pass

class RowShape:
    wing_id: int
"""
    assert count_local_tables(src) == 4


def test_negative_schema_rule_tests_inside_raises_do_not_count() -> None:
    src = """
import types
import pytest
import pgdorm as pgd

def test_bad() -> None:
    with pytest.raises(pgd.errors.SchemaLintError):
        class Bad(pgd.Table):
            x: pgd.Col[int]
    with pytest.raises(pgd.errors.SchemaLintError):
        types.new_class("AlsoBad", (pgd.Table,))

def test_built() -> None:
    types.new_class("Built", (pgd.Table,))
    type("Typed", (pgd.Table,), {})
"""
    assert count_local_tables(src) == 2


def test_async_with_raises_also_marks_negatives() -> None:
    src = """
import pytest
import pgdorm as pgd

async def test_bad() -> None:
    async with ctx():
        class Counted(pgd.Table):
            pass
    with pytest.raises(ValueError), other():
        class Negative(pgd.Table):
            pass
"""
    assert count_local_tables(src) == 1


def test_multi_statement_raises_is_counted_and_negative_guardrail_marker_exempts_cleanly() -> None:
    # Multi-statement `with pytest.raises(...)` no longer gets a free exemption (closes masking).
    masked_src = """
import pytest
import pgdorm as pgd

def test_masked() -> None:
    with pytest.raises(pgd.errors.PostgresError):
        class Masked(pgd.Table):
            masked_id: pgd.Col[int] = pgd.pk()
        do_work(Masked)
"""
    assert count_local_tables(masked_src) == 1

    # `@pytest.mark.negative_guardrail` exempts tables when paired with a single-statement raises.
    clean_src = """
import pytest
import pgdorm as pgd

@pytest.mark.negative_guardrail
async def test_clean_guardrail() -> None:
    class GuardTable(pgd.Table):
        guard_table_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.errors.SchemaLintError):
        pgd.Registry(GuardTable).freeze()
"""
    assert count_local_tables(clean_src) == 0

    # Marker without a single-statement `pytest.raises` does NOT exempt local tables.
    abused_src = """
import pytest
import pgdorm as pgd

@pytest.mark.negative_guardrail
def test_no_raises() -> None:
    class Positive(pgd.Table):
        positive_id: pgd.Col[int] = pgd.pk()

@pytest.mark.negative_guardrail
def test_multi_stmt_raises_only() -> None:
    class AlsoCounted(pgd.Table):
        also_counted_id: pgd.Col[int] = pgd.pk()
    with pytest.raises(pgd.errors.PostgresError):
        step_one(AlsoCounted)
        step_two(AlsoCounted)
"""
    assert count_local_tables(abused_src) == 2


def _sample_budget(limits: BudgetLimits) -> Budget:
    return Budget(
        limits=limits,
        function_args_caps=frozendict(),
        test_local_tables=frozendict(),
        unreferenced_public_api=frozendict(),
    )


def test_collect_scalar_limits_counts_ast_metrics(tmp_path: Path) -> None:
    (tmp_path / "__init__.py").write_text(
        'from ._typed import pub_leak\n__all__ = ["A", "B", "pub_leak"]\n',
        encoding="utf-8",
    )
    migrate_dir = tmp_path / "migrate"
    migrate_dir.mkdir()
    (migrate_dir / "__init__.py").write_text(
        '__all__: list[str] = ["M1", "M2"]\n', encoding="utf-8"
    )
    (tmp_path / "_typed.py").write_text(
        "import typing as t\n"
        "from typing import Any as AnyAlias, cast\n"
        "def g(x: AnyAlias, y: t.Any) -> int:\n"
        "    a = cast(int, getattr(x, 'v', x))  # ty: ignore[invalid-assignment]\n"
        "    return t.cast(int, a)  # pragma: no cover  # dead branch\n"
        "def pub_leak(x: object) -> None:\n"
        "    pass\n",
        encoding="utf-8",
    )

    metrics = collect_scalar_limits(tmp_path)
    assert metrics == ScalarMetrics(
        typing_casts=2,
        typing_any=2,
        ty_ignores=1,
        coverage_pragmas=1,
        typing_public_objects=1,
        getattr_calls=1,
        public_api_root=3,
        public_api_migrate=2,
    )


def test_load_budget_tolerates_missing_typing_any_and_legacy_keys(tmp_path: Path) -> None:
    toml_path = tmp_path / "budget.toml"
    toml_path.write_text(
        "[limits]\n"
        "function_args = 8\n"
        "function_cognitive = 15\n"
        "legacy_extra = 4\n"
        "\n[legacy_section]\n"
        "entry = 90.0\n",
        encoding="utf-8",
    )
    loaded = load_budget(toml_path)
    assert loaded.limits.typing_casts == 16
    assert loaded.limits.typing_any is None
    assert (
        scalar_limit_violations(
            loaded.limits,
            ScalarMetrics(
                typing_casts=15,
                typing_any=99,
                public_api_root=174,
                public_api_migrate=97,
            ),
        )
        == []
    )


def test_scalar_limit_violations_reports_overruns() -> None:
    limits = BudgetLimits(
        function_args=8,
        function_cognitive=15,
        typing_casts=15,
        typing_any=30,
        ty_ignores=10,
        coverage_pragmas=4,
        typing_public_objects=150,
        getattr_calls=100,
        public_api_root=174,
        public_api_migrate=97,
        docs_branch_cov=70.0,
        sql_branch_cov=100.0,
    )
    over = ScalarMetrics(
        typing_casts=16,
        typing_any=31,
        ty_ignores=11,
        coverage_pragmas=5,
        typing_public_objects=151,
        getattr_calls=101,
        public_api_root=175,
        public_api_migrate=98,
    )
    violations = scalar_limit_violations(limits, over)
    assert len(violations) == 8
    for key in (
        "typing_casts",
        "typing_any",
        "ty_ignores",
        "coverage_pragmas",
        "typing_public_objects",
        "getattr_calls",
        "public_api_root",
        "public_api_migrate",
    ):
        assert any(f"[limits].{key}:" in msg for msg in violations)


def test_render_budget_auto_tightens_scalar_limits_and_respects_accept_new_debt(
    tmp_path: Path,
) -> None:
    budget = _sample_budget(
        BudgetLimits(
            function_args=8,
            function_cognitive=15,
            typing_casts=16,
            typing_any=None,
            getattr_calls=110,
            public_api_root=194,
            public_api_migrate=164,
            docs_branch_cov=70.0,
            sql_branch_cov=100.0,
        )
    )
    tighter = ScalarMetrics(
        typing_casts=15,
        typing_any=30,
        ty_ignores=10,
        coverage_pragmas=5,
        typing_public_objects=200,
        getattr_calls=101,
        public_api_root=174,
        public_api_migrate=97,
    )
    rendered = render_budget(budget, accept_new_debt=False, scalar_metrics=tighter)
    out_path = tmp_path / "tightened.toml"
    out_path.write_text(rendered, encoding="utf-8")
    reloaded = load_budget(out_path)
    assert reloaded.limits.typing_casts == 15
    assert reloaded.limits.typing_any == 30
    assert reloaded.limits.coverage_pragmas == 5
    assert reloaded.limits.getattr_calls == 101
    assert reloaded.limits.public_api_root == 174
    assert reloaded.limits.public_api_migrate == 97

    regressed = ScalarMetrics(
        typing_casts=19,
        typing_any=35,
        coverage_pragmas=8,
        getattr_calls=120,
        public_api_root=180,
        public_api_migrate=110,
    )
    # Without --accept-new-debt, caps stay pinned at the tightened ceiling.
    refused = render_budget(reloaded, accept_new_debt=False, scalar_metrics=regressed)
    refused_path = tmp_path / "refused.toml"
    refused_path.write_text(refused, encoding="utf-8")
    reloaded_refused = load_budget(refused_path)
    assert reloaded_refused.limits.typing_casts == 15
    assert reloaded_refused.limits.typing_any == 30
    assert reloaded_refused.limits.coverage_pragmas == 5
    assert reloaded_refused.limits.getattr_calls == 101
    assert reloaded_refused.limits.public_api_root == 174
    assert reloaded_refused.limits.public_api_migrate == 97

    # With --accept-new-debt, caps rise to the live count.
    accepted = render_budget(reloaded, accept_new_debt=True, scalar_metrics=regressed)
    accepted_path = tmp_path / "accepted.toml"
    accepted_path.write_text(accepted, encoding="utf-8")
    reloaded_accepted = load_budget(accepted_path)
    assert reloaded_accepted.limits.typing_casts == 19
    assert reloaded_accepted.limits.typing_any == 35
    assert reloaded_accepted.limits.coverage_pragmas == 8
    assert reloaded_accepted.limits.getattr_calls == 120
    assert reloaded_accepted.limits.public_api_root == 180
    assert reloaded_accepted.limits.public_api_migrate == 110

    # `typing_casts` never auto-ratchets below the non-punitive floor (`MIN_TYPING_CASTS_CAP`).
    low_casts = ScalarMetrics(
        typing_casts=1,
        typing_any=0,
        ty_ignores=5,
        coverage_pragmas=2,
        typing_public_objects=120,
        public_api_root=174,
        public_api_migrate=97,
    )
    floored = render_budget(reloaded, accept_new_debt=False, scalar_metrics=low_casts)
    floored_path = tmp_path / "floored.toml"
    floored_path.write_text(floored, encoding="utf-8")
    reloaded_floored = load_budget(floored_path)
    assert reloaded_floored.limits.typing_casts == MIN_TYPING_CASTS_CAP
    assert reloaded_floored.limits.ty_ignores == 5
    assert reloaded_floored.limits.coverage_pragmas == 2
    assert reloaded_floored.limits.typing_public_objects == 120


def test_typer_cli_endpoint_arg_exemption_is_strictly_scoped() -> None:
    import ast

    from archmap.metrics import _walk_fn_args

    src = """
@app.command()
def render(a, b, c, d, e, f, g, h, i, j):
    pass

@app.callback()
def main_cb(a, b, c, d, e, f, g, h, i):
    pass

def helper(a, b, c, d, e, f, g, h, i):
    pass
"""
    tree = ast.parse(src)
    cli_counts: dict[str, int] = {}
    _walk_fn_args(tree.body, "python/pgdorm/migrate/_cli/_typer_app.py", (), cli_counts)
    assert cli_counts == {"python/pgdorm/migrate/_cli/_typer_app.py::helper": 9}

    other_counts: dict[str, int] = {}
    _walk_fn_args(tree.body, "python/pgdorm/runtime/_exec.py", (), other_counts)
    assert set(other_counts) == {
        "python/pgdorm/runtime/_exec.py::render",
        "python/pgdorm/runtime/_exec.py::main_cb",
        "python/pgdorm/runtime/_exec.py::helper",
    }


def test_package_line_budget_ratchets_and_reports_overruns(tmp_path: Path) -> None:
    counts = package_line_counts(
        {
            "python/pgdorm/__init__.py": 300,
            "python/pgdorm/enums.py": 120,
            "python/pgdorm/model/_expr/_ast.py": 450,
            "python/pgdorm/query/_ast/_select.py": 500,
            "tools/repo_lint.py": 999,
        }
    )
    assert counts["root"] == 420
    assert counts["model"] == 450
    assert counts["query"] == 500
    assert counts["migrate"] == 0

    assert round_package_cap(0) == 0
    assert round_package_cap(1) == 250
    assert round_package_cap(250) == 250
    assert round_package_cap(251) == 500

    caps = {"model": 500, "query": 500, "root": 500}
    assert package_line_violations(caps, counts) == []
    over = package_line_violations(caps, {**counts, "model": 501})
    assert len(over) == 1
    assert "[package_lines].model: 501 lines > cap 500" in over[0]

    budget = Budget(
        limits=BudgetLimits(function_args=8, function_cognitive=15),
        function_args_caps=frozendict(),
        test_local_tables=frozendict(),
        unreferenced_public_api=frozendict(),
        package_lines=frozendict({"model": 750, "query": 500, "root": 500}),
    )
    tightened_txt = render_budget(
        budget,
        accept_new_debt=False,
        scalar_metrics=ScalarMetrics(
            typing_casts=12, typing_any=0, public_api_root=10, public_api_migrate=10
        ),
        layer_lines={"model": 450, "query": 600, "root": 420},
    )
    tight_path = tmp_path / "tight.toml"
    tight_path.write_text(tightened_txt, encoding="utf-8")
    reloaded = load_budget(tight_path)
    # model shrinks 750 -> 500; query refuses to grow without --accept-new-debt (stays 500).
    assert reloaded.package_lines["model"] == 500
    assert reloaded.package_lines["query"] == 500

    accepted_txt = render_budget(
        budget,
        accept_new_debt=True,
        scalar_metrics=ScalarMetrics(
            typing_casts=12, typing_any=0, public_api_root=10, public_api_migrate=10
        ),
        layer_lines={"model": 450, "query": 600, "root": 420},
    )
    acc_path = tmp_path / "accepted.toml"
    acc_path.write_text(accepted_txt, encoding="utf-8")
    assert load_budget(acc_path).package_lines["query"] == 750
