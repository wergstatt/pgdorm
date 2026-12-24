from pathlib import Path

from docsgen.paths import REPO_ROOT
from docsgen.prose_api_check import (
    check_prose_api_names,
    check_readme_prose,
    check_removed_feature_prose,
)
from docsgen.prose_truth_check import (
    check_fenced_pgdorm_imports,
    check_stale_count_phrases,
    check_unreferenced_public_api,
)
from docsgen.regions import Region
from docsgen.sig_sync import render_sig, render_symbol_code
from docsgen.usage_index import collect_unreferenced_public_api

_FAKE_DOC = REPO_ROOT / "docs" / "guide" / "_sample.md"


def test_accepts_real_public_apis_and_documented_forbidden_examples() -> None:
    text = (
        "Use `pgd.select`, `pgd.cte`, `pgdm.Migration`, `pool.one()`, `tx.pipeline()`, "
        "and `.allow_full_table(reason=...)`. Never call `pgd.raw(...)` or `pool.query_raw()`."
    )
    assert check_prose_api_names(_FAKE_DOC, text) == []


def test_flags_unknown_prose_apis() -> None:
    text = (
        "Call `pgd.write_cte`, `pool.first()`, `pgd.set_telemetry`, "
        "`pgdm.MigrationGhost`, and `.allow_unfiltered()`."
    )
    errors = check_prose_api_names(_FAKE_DOC, text)
    joined = "\n".join(errors)
    assert "`pgd.write_cte`" in joined
    assert "`pool.first`" in joined
    assert "`pgd.set_telemetry`" in joined
    assert "`pgdm.MigrationGhost`" in joined
    assert "`.allow_unfiltered`" in joined


def test_ignores_fenced_code_blocks() -> None:
    text = "```python\npg.nonexistent_in_fence()\n```\n"
    assert check_prose_api_names(_FAKE_DOC, text) == []


def test_checks_orm_class_methods_and_kwargs() -> None:
    good = (
        "Use `Col.in_any(values)`, `Select.for_update(nowait=True, skip_locked=False)`, "
        "`Update.set(name='Koko')`, `Insert.on_conflict_do_update(by_name=True)`, "
        "`Pool.json(stmt, mode=JsonMode.CLIENT)`, and `Transaction.pipeline(commit=True)`."
    )
    assert check_prose_api_names(_FAKE_DOC, good) == []

    bad = (
        "Bad: `Col.in_(values)`, `Col.set(value)`, `Pool.copy_arrow()`, "
        "`Select.for_update(wait=True)`, and `Select.join_lateral(subq, mode='left')`."
    )
    errors = check_prose_api_names(_FAKE_DOC, bad)
    joined = "\n".join(errors)
    assert "`Col.in_`" in joined
    assert "`Col.set`" in joined
    assert "`Pool.copy_arrow`" in joined
    assert "`wait=`" in joined
    assert "`Select.for_update(...)`" in joined
    assert "`mode=`" in joined
    assert "`Select.join_lateral(...)`" in joined


def test_checks_module_testing_and_instance_call_kwargs() -> None:
    good = (
        "Use `pgd.fk(Guest, on_delete=pgd.enums.OnDelete.CASCADE, "
        "options=pgd.FkOptions(auto_index=True))`, "
        "`pgd.col(unique=pgd.enums.UniqueNulls.DISTINCT)`, "
        "`pgdm.MigrationApp(SCHEMA, policy=pgdm.MigrationPolicy())`, "
        "`pool.explain(q, pgd.ExplainOptions(disable_seqscan=True))`, "
        "`pool.transaction(pgd.TxOptions(local_settings={}))`, "
        "`tx.explain(q, pgd.ExplainOptions(analyze=True))`, "
        "`pipe.stage(StageTbl, rows, pgd.StageOptions(index_on=(StageTbl.email,), analyze=True))`, "
        "`sql_coverage(SqlCoverageConfig(exact_counts=True))`, and "
        "`SqlCoverageRecorder(SqlCoverageConfig(sources=('pgdorm.migrate',)))`."
    )
    assert check_prose_api_names(_FAKE_DOC, good) == []

    bad = (
        "Bad: `pgd.fk(Guest, auto_index=True)`, `pgd.col(nulls=pgd.enums.UniqueNulls.DISTINCT)`, "
        "`pgdm.MigrationApp(SCHEMA, lock_timeout='2s')`, "
        "`pool.explain(q, disable_seqscan=True)`, `pool.transaction(local_settings={})`, "
        "`tx.explain(q, disable_seqscan=True)`, `pipe.stage(StageTbl, rows, index_on=())`, "
        "`pgdorm.testing.assert_sql_cov(rep, bogus=1)`, "
        "`sql_coverage(exact_counts=True)`, and `SqlCoverageRecorder(sources=('pgdorm.migrate',))`."
    )
    errors = check_prose_api_names(_FAKE_DOC, bad)
    joined = "\n".join(errors)
    for expected in (
        "`auto_index=`",
        "`pgd.fk(...)`",
        "`nulls=`",
        "`pgd.col(...)`",
        "`lock_timeout=`",
        "`pgdm.MigrationApp(...)`",
        "`disable_seqscan=`",
        "`pool.explain(...)`",
        "`local_settings=`",
        "`pool.transaction(...)`",
        "`tx.explain(...)`",
        "`index_on=`",
        "`pipe.stage(...)`",
        "`bogus=`",
        "`pgt.assert_sql_cov(...)`",
        "`exact_counts=`",
        "`sql_coverage(...)`",
        "`sources=`",
        "`SqlCoverageRecorder(...)`",
    ):
        assert expected in joined, f"missing {expected} in:\n{joined}"


def test_sig_sync_deduplicates_inherited_executor_methods_across_handles() -> None:
    pool_sig = render_symbol_code("pgdorm", "Pool")
    for method in (
        "async def one[RetT](",
        "async def all[RetT](",
        "async def update_versioned[T: Table](",
        "async def json_one(",
        "async def notify(",
    ):
        assert method in pool_sig, f"missing {method} from Pool signature"
    # Read-only `_ReadExecutor` methods are rendered once on `ReadPool`, not duplicated on `Pool`.
    assert "async def get[T: Table](" not in pool_sig

    read_sig = render_symbol_code("pgdorm.typing", "ReadPool")
    assert "async def one[RetT](" in read_sig
    assert "async def get[T: Table](" in read_sig
    assert "async def update_versioned" not in read_sig

    # Secondary handles skip both shared mixins and link to canonical `ReadPool`/`Pool` anchors.
    tx_sig = render_symbol_code("pgdorm", "Transaction")
    assert "async def update_versioned" not in tx_sig
    assert "async def get[T: Table](" not in tx_sig
    read_tx_sig = render_symbol_code("pgdorm.typing", "ReadTransaction")
    assert "async def one[RetT](" not in read_tx_sig

    runtime_ctx = type("_Ctx", (), {"src": REPO_ROOT / "docs/reference/runtime-and-pool.md"})()
    tx_block = render_sig(
        runtime_ctx, Region(kind="sig", arg="pgdorm:Transaction", body="", start=0, end=0)
    )
    assert "[`ReadPool`](#ReadPool) and [`Pool`](#Pool)" in tx_block
    read_tx_block = render_sig(
        runtime_ctx,
        Region(kind="sig", arg="pgdorm.typing:ReadTransaction", body="", start=0, end=0),
    )
    assert "[`ReadPool`](#ReadPool)" in read_tx_block
    assert "[`Pool`](#Pool)" not in read_tx_block

    testing_ctx = type("_Ctx", (), {"src": REPO_ROOT / "docs/reference/typing-and-testing.md"})()
    testdb_block = render_sig(
        testing_ctx, Region(kind="sig", arg="pgdorm.testing:TestDB", body="", start=0, end=0)
    )
    assert "[`ReadPool`](runtime-and-pool.md#ReadPool)" in testdb_block
    assert "[`Pool`](runtime-and-pool.md#Pool)" in testdb_block


def test_sig_sync_renders_custom_init_on_dataclass_constraints() -> None:
    check_sig = render_symbol_code("pgdorm", "Check")
    assert (
        "def __init__(self, predicate: BoolPredicate, *, enforced: bool = True) -> None: ..."
        in check_sig
    )
    index_sig = render_symbol_code("pgdorm", "Index")
    assert "where: BoolPredicate | None = None" in index_sig
    uq_sig = render_symbol_code("pgdorm", "Unique")
    assert "first: ColRefArg, *rest: ColRefArg, nulls: UniqueNulls | None = None" in uq_sig


def test_fenced_pgdorm_imports_checks_deduplicated_exports() -> None:
    bad = (
        "```python\n"
        "from pgdorm import NonExistentSymbol, ReadPool\n"
        "from pgdorm.testing import GhostHelper\n"
        "from pgdorm.migrate import PhantomOp\n"
        "```\n"
    )
    errors = check_fenced_pgdorm_imports(_FAKE_DOC, bad)
    joined = "\n".join(errors)
    assert "`NonExistentSymbol` from `pgdorm`" in joined
    assert "`ReadPool` from `pgdorm`" in joined
    assert "`GhostHelper` from `pgdorm.testing`" in joined
    assert "`PhantomOp` from `pgdorm.migrate`" in joined

    good = (
        '```python title="app.py"\n'
        "from pgdorm import Pool, select, typing as pgt\n"
        "from pgdorm.typing import ReadPool\n"
        "from pgdorm.testing import TestDB, assert_compiles\n"
        "from pgdorm.migrate import Migration\n"
        "```\n"
    )
    assert check_fenced_pgdorm_imports(_FAKE_DOC, good) == []


def test_stale_count_phrases_flags_outside_regions_only() -> None:
    text = (
        "<!-- dorm:hero -->\n"
        "10-minute read across 8 ORMs.\n"
        "<!-- /dorm:hero -->\n"
        "This 10-minute read compares all 8 ORMs.\n"
    )
    errors = check_stale_count_phrases(_FAKE_DOC, text, live_orm_count=7)
    assert len(errors) == 2
    assert "10-minute read" in errors[0]
    assert "8 ORMs" in errors[1]

    ok = "All 7 ORMs execute against PostgreSQL 18 across 10 ORM/migration stacks.\n"
    assert check_stale_count_phrases(_FAKE_DOC, ok, live_orm_count=7) == []

    hyphen_bad = "Dive into the [4-ORM Benchmarks](https://example.com) now.\n"
    hyphen_errs = check_stale_count_phrases(_FAKE_DOC, hyphen_bad, live_orm_count=5)
    assert len(hyphen_errs) == 1
    assert "4-ORM" in hyphen_errs[0]


def test_unreferenced_public_api_ratchet_catches_new_symbols(tmp_path: Path) -> None:
    budget = tmp_path / "budget.toml"
    budget.write_text(
        "[unreferenced_public_api]\n"
        '"pgdorm" = ["OldGap"]\n'
        '"pgdorm.migrate" = []\n'
        '"pgdorm.testing" = []\n'
        '"cli" = ["objects-check"]\n',
        encoding="utf-8",
    )
    current = {
        "pgdorm": ("OldGap", "BrandNewApi"),
        "pgdorm.migrate": (),
        "pgdorm.testing": (),
        "cli": ("objects-check", "new-cmd"),
    }
    errors = check_unreferenced_public_api(budget, current=current)
    assert len(errors) == 2
    assert "`pgdorm:BrandNewApi`" in errors[0]
    assert "`cli:new-cmd`" in errors[1]

    shrunk = {
        "pgdorm": (),
        "pgdorm.migrate": (),
        "pgdorm.testing": (),
        "cli": ("objects-check",),
    }
    assert check_unreferenced_public_api(budget, current=shrunk) == []


def test_unreferenced_public_api_excludes_exceptions_and_type_aliases() -> None:
    live = collect_unreferenced_public_api()
    for excluded in ("PgdormError", "AdminShutdownError", "Float4", "Timestamp", "TsQuery"):
        assert excluded not in live["pgdorm"]
    assert "MigrationOp" not in live["pgdorm.migrate"]


def test_check_readme_prose_passes_on_repo_readme() -> None:
    assert check_readme_prose() == []


def test_removed_feature_prose_guard_flags_all_cut_tokens() -> None:
    sample = (
        "Install `[arrow]` or run `pgdorm rollback`, `pgdorm objects`, "
        "`pgdorm plan --offline`, `sync_object_mirror`, `check_object_mirror`.\n"
        "Use `joined=True`, `QualifyClause`, 19 variants, `TemporalPrimaryKey`, "
        "`split_load()`, `nested_json()`, `stage_arrow`, `copy_to_arrow`, "
        "`StayPreferences`, typed PL/pgSQL trigger, and shifts & triggers.\n"
    )
    errors = check_removed_feature_prose(_FAKE_DOC, sample)
    joined = "\n".join(errors)
    for token in (
        "[arrow]",
        "joined=True",
        "pgdorm rollback",
        "pgdorm objects",
        "sync_object_mirror",
        "check_object_mirror",
        "QualifyClause",
        "19 variants",
        "TemporalPrimaryKey",
        "split_load",
        "nested_json",
        "stage_arrow",
        "copy_to_arrow",
        "StayPreferences",
        "typed PL/pgSQL trigger",
        "shifts & triggers",
        "pgdorm plan --offline",
    ):
        assert f"`{token}`" in joined

    # `pgdorm migration render --offline` is a live CLI command and must remain allowed.
    ok_offline = "Run `pgdorm migration render --offline`.\n"
    assert check_removed_feature_prose(_FAKE_DOC, ok_offline) == []

    # Also enforced through `check_prose_api_names` including fenced bash snippets.
    fenced_bash = "```bash\nuv add pgdorm[arrow]\n```\n"
    assert any("`[arrow]`" in err for err in check_prose_api_names(_FAKE_DOC, fenced_bash))


def test_removed_feature_prose_guard_allows_benchmark_slugs_and_comments() -> None:
    bench_doc = REPO_ROOT / "docs" / "benchmarks" / "split-load.md"
    ok_bench = (
        "# 5 · Parent + Children Graph Load (`split_load`)\n"
        "<!-- dorm:bench split_load -->\n"
        "<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval -->\n"
        "async def nested_json_bookings(self) -> bytes: ...\n"
    )
    assert check_removed_feature_prose(bench_doc, ok_bench) == []
    assert check_removed_feature_prose(_FAKE_DOC, "<!-- split_load -->\n") == []
    assert check_removed_feature_prose(REPO_ROOT / "README.md", "[arrow]\n") == []
