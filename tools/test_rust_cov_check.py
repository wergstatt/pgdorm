"""Unit tests for `tools/rust_cov_check.py`."""

import subprocess
from pathlib import Path

from rust_cov_check import (
    LLVM_COV_CLEAN_CMD,
    LLVM_COV_RUN_CMD,
    CoverageReport,
    CrateCoverage,
    MetricTotals,
    RustCovBudget,
    check_budget_not_lowered,
    check_crate_floors,
    check_diff_coverage,
    load_rust_cov_budget,
    parse_llvm_cov_json,
    parse_unified_diff,
    ratchet_budget_text,
    resolve_diff_base,
)


def _sample_llvm_json() -> dict[str, object]:
    return {
        "data": [
            {
                "files": [
                    {
                        "filename": "/repo/crates/pgdorm-ir/src/ident.rs",
                        "summary": {
                            "lines": {"covered": 90, "count": 100},
                            "regions": {"covered": 85, "count": 100},
                        },
                        "segments": [
                            [10, 1, 3, True, True, False],
                            [15, 1, 0, True, True, False],
                            [18, 1, 1, True, True, False],
                        ],
                    },
                    {
                        "filename": "/repo/crates/pgdorm-wire/src/new_mod.rs",
                        "summary": {
                            "lines": {"covered": 0, "count": 5},
                            "regions": {"covered": 0, "count": 5},
                        },
                        "segments": [
                            [1, 1, 0, True, True, False],
                            [5, 1, 0, True, True, False],
                        ],
                    },
                ]
            }
        ]
    }


def test_parse_llvm_cov_json_and_crate_floors() -> None:
    report = parse_llvm_cov_json(_sample_llvm_json())
    assert report.crates["pgdorm-ir"].lines.percent == 90.0
    assert report.crates["pgdorm-ir"].regions.percent == 85.0

    ok_budget = RustCovBudget(
        diff_floor=90.0,
        lines={"pgdorm-ir": 85.0},
        regions={"pgdorm-ir": 85.0},
    )
    assert check_crate_floors(report, ok_budget) == []

    strict_budget = RustCovBudget(
        diff_floor=90.0,
        lines={"pgdorm-ir": 92.0, "pgdorm-compiler": 80.0},
        regions={"pgdorm-ir": 86.0},
    )
    errors = check_crate_floors(report, strict_budget)
    assert len(errors) == 3
    assert any("pgdorm-compiler" in e and "missing" in e for e in errors)
    assert any("pgdorm-ir: line coverage" in e for e in errors)
    assert any("pgdorm-ir: region coverage" in e for e in errors)


def test_diff_coverage_and_new_zero_percent_file_rejection() -> None:
    report = parse_llvm_cov_json(_sample_llvm_json())
    diff_text = (
        "--- a/crates/pgdorm-ir/src/ident.rs\n"
        "+++ b/crates/pgdorm-ir/src/ident.rs\n"
        "@@ -10,0 +10,3 @@\n"
        "@@ -15,0 +16,1 @@\n"
        "--- /dev/null\n"
        "+++ b/crates/pgdorm-wire/src/new_mod.rs\n"
        "@@ -0,0 +1,4 @@\n"
        "--- a/crates/pgdorm-py/src/lib.rs\n"
        "+++ b/crates/pgdorm-py/src/lib.rs\n"
        "@@ -1,0 +1,5 @@\n"
    )
    diff = parse_unified_diff(diff_text)
    assert diff.added_lines["crates/pgdorm-ir/src/ident.rs"] == {10, 11, 12, 16}
    assert "crates/pgdorm-wire/src/new_mod.rs" in diff.new_files

    summary, errors = check_diff_coverage(
        report,
        diff,
        min_diff_cov=90.0,
        measured_crates=frozenset({"pgdorm-ir", "pgdorm-wire"}),
    )
    assert summary.covered == 3
    assert summary.executable == 8
    assert summary.misses["crates/pgdorm-ir/src/ident.rs"] == (16,)
    assert any("new Rust source file `crates/pgdorm-wire/src/new_mod.rs`" in e for e in errors)
    assert any("Rust diff coverage 37.5%" in e for e in errors)


def test_budget_ratchet_tightens_upward_and_blocks_downgrade(tmp_path: Path) -> None:
    base = (
        "[limits]\n"
        "rust_diff_cov = 90.0\n"
        "\n"
        "[rust_coverage.lines]\n"
        '"pgdorm-ir" = 85.0\n'
        '"pgdorm-wire" = 45.0\n'
        "\n"
        "[rust_coverage.regions]\n"
        '"pgdorm-ir" = 84.0\n'
        '"pgdorm-wire" = 43.5\n'
    )
    budget_file = tmp_path / "budget.toml"
    budget_file.write_text(base, encoding="utf-8")
    loaded = load_rust_cov_budget(budget_file)
    assert loaded.diff_floor == 90.0
    assert loaded.lines["pgdorm-ir"] == 85.0

    report = CoverageReport(
        crates={
            "pgdorm-ir": CrateCoverage(
                crate="pgdorm-ir",
                lines=MetricTotals(covered=887, count=1000),
                regions=MetricTotals(covered=863, count=1000),
            ),
            "pgdorm-wire": CrateCoverage(
                crate="pgdorm-wire",
                lines=MetricTotals(covered=420, count=1000),
                regions=MetricTotals(covered=410, count=1000),
            ),
        },
        file_line_hits={},
    )
    tightened = ratchet_budget_text(base, report)
    assert '"pgdorm-ir" = 88.5' in tightened
    assert '"pgdorm-ir" = 86.0' in tightened
    # Never lowers existing floor even when current measurement is below it.
    assert '"pgdorm-wire" = 45.0' in tightened
    assert '"pgdorm-wire" = 43.5' in tightened

    assert check_budget_not_lowered(tightened, base) == []
    lowered = base.replace('"pgdorm-wire" = 45.0', '"pgdorm-wire" = 40.0')
    downgrade_errors = check_budget_not_lowered(lowered, base)
    assert len(downgrade_errors) == 1
    assert "lowered from 45.0% to 40.0%" in downgrade_errors[0]


def test_budget_ratchet_allows_deleted_workspace_crate_and_blocks_live_removal() -> None:
    base = (
        "[rust_coverage.lines]\n"
        '"pgdorm-ir" = 85.0\n'
        '"pgdorm-wire" = 45.0\n'
        '"pgdorm-retired" = 90.0\n'
        "\n"
        "[rust_coverage.regions]\n"
        '"pgdorm-ir" = 84.0\n'
        '"pgdorm-wire" = 43.5\n'
        '"pgdorm-retired" = 86.0\n'
    )
    dropped_retired = (
        "[rust_coverage.lines]\n"
        '"pgdorm-ir" = 85.0\n'
        '"pgdorm-wire" = 45.0\n'
        "\n"
        "[rust_coverage.regions]\n"
        '"pgdorm-ir" = 84.0\n'
        '"pgdorm-wire" = 43.5\n'
    )
    live_workspace = frozenset({"pgdorm-ir", "pgdorm-wire"})
    # Deleted workspace crate is permitted to drop its obsolete floor.
    assert check_budget_not_lowered(dropped_retired, base, workspace_crates=live_workspace) == []
    # Without workspace_crates context, any removal is still rejected.
    default_errors = check_budget_not_lowered(dropped_retired, base)
    assert len(default_errors) == 2
    assert all("pgdorm-retired" in err for err in default_errors)

    # Removing a floor for a crate still present in Cargo.toml workspace members fails.
    dropped_live = (
        '[rust_coverage.lines]\n"pgdorm-ir" = 85.0\n\n[rust_coverage.regions]\n"pgdorm-ir" = 84.0\n'
    )
    live_errors = check_budget_not_lowered(dropped_live, base, workspace_crates=live_workspace)
    assert len(live_errors) == 2
    assert any("[rust_coverage.lines] removed crate `pgdorm-wire`" in err for err in live_errors)
    assert any("[rust_coverage.regions] removed crate `pgdorm-wire`" in err for err in live_errors)
    assert not any("pgdorm-retired" in err for err in live_errors)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def test_llvm_cov_cleans_stale_workspace_artifacts_and_resolves_auto_diff_base(
    tmp_path: Path,
) -> None:
    assert LLVM_COV_CLEAN_CMD == ("cargo", "llvm-cov", "clean", "--locked", "--workspace")
    assert "--no-report" in LLVM_COV_RUN_CMD

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@pgdorm.dev")
    _git(repo, "config", "user.name", "Test")

    src = repo / "crates" / "pgdorm-ir" / "src" / "lib.rs"
    src.parent.mkdir(parents=True)
    src.write_text("pub fn a() -> i32 { 1 }\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Without origin/main ref, clean working tree falls back to HEAD~1.
    assert resolve_diff_base("origin/main", repo_root=repo) == "origin/main"
    assert resolve_diff_base("auto", repo_root=repo) == "HEAD~1"

    # Point refs/remotes/origin/main at base; HEAD == origin/main still falls back to HEAD~1.
    _git(repo, "update-ref", "refs/remotes/origin/main", base_sha)
    assert resolve_diff_base("auto", repo_root=repo) == "HEAD~1"

    # Multi-commit branch ahead of origin/main resolves auto to merge-base (full-stack diff).
    for idx in (2, 3):
        src.write_text(f"pub fn a() -> i32 {{ {idx} }}\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"commit {idx}")
    assert resolve_diff_base("auto", repo_root=repo) == base_sha

    # Uncommitted edits under crates/ diff against HEAD instead.
    src.write_text("pub fn a() -> i32 { 4 }\n", encoding="utf-8")
    assert resolve_diff_base("auto", repo_root=repo) == "HEAD"


def test_resolve_diff_base_uses_merge_base_when_explicit_ref_advances(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@pgdorm.dev")
    _git(repo, "config", "user.name", "Test")

    src = repo / "crates" / "pgdorm-ir" / "src" / "lib.rs"
    src.parent.mkdir(parents=True)
    src.write_text("pub fn a() -> i32 { 1 }\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "fork point")
    fork_sha = _git(repo, "rev-parse", "HEAD")

    # Missing ref falls back to the literal diff_base string.
    assert resolve_diff_base("origin/main", repo_root=repo) == "origin/main"

    # Advance main (origin/main) ahead of the fork point, while feature branch diverges.
    _git(repo, "checkout", "-b", "feature")
    src.write_text("pub fn a() -> i32 { 2 }\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature commit")

    _git(repo, "checkout", "main")
    other = repo / "crates" / "pgdorm-ir" / "src" / "other.rs"
    other.write_text("pub fn b() -> i32 { 9 }\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "main advances")
    main_tip = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", main_tip)

    _git(repo, "checkout", "feature")
    assert resolve_diff_base("origin/main", repo_root=repo) == fork_sha
