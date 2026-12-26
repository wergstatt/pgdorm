"""Unit tests for the parallel fail-slow DAG verifier (`tools/verify.py`)."""

import subprocess
import threading
import time
from pathlib import Path

import pytest

from verify import TaskResult, run_dag
from verify_tasks import TaskSpec, build_tasks, filter_tasks, xdist_workers


def test_dag_runs_independent_tasks_in_parallel_and_respects_deps() -> None:
    started: list[str] = []
    barrier = threading.Barrier(2, timeout=2.0)

    def runner(task: TaskSpec) -> TaskResult:
        started.append(task.name)
        if task.name in {"a", "b"}:
            barrier.wait()
        return TaskResult(name=task.name, status="passed", elapsed_s=0.01, returncode=0)

    tasks = (
        TaskSpec(name="a", cmd=("true",)),
        TaskSpec(name="b", cmd=("true",)),
        TaskSpec(name="c", cmd=("true",), deps=("a", "b")),
    )
    results = run_dag(tasks, max_weight=4, runner=runner)
    assert [r.status for r in results] == ["passed", "passed", "passed"]
    assert started[-1] == "c"


def test_dag_fail_slow_runs_unrelated_siblings_and_skips_dependents() -> None:
    def runner(task: TaskSpec) -> TaskResult:
        rc = 1 if task.name == "build" else 0
        return TaskResult(
            name=task.name,
            status="failed" if rc else "passed",
            elapsed_s=0.01,
            returncode=rc,
            output="boom" if rc else "",
        )

    tasks = (
        TaskSpec(name="lint", cmd=("true",)),
        TaskSpec(name="build", cmd=("false",)),
        TaskSpec(name="test", cmd=("true",), deps=("build",)),
    )
    results = {r.name: r for r in run_dag(tasks, max_weight=4, runner=runner)}
    assert results["lint"].status == "passed"
    assert results["build"].status == "failed"
    assert results["test"].status == "skipped"
    assert "build" in results["test"].output


def test_dag_enforces_lock_group_mutual_exclusion() -> None:
    in_cargo = 0
    max_concurrent_cargo = 0
    lock = threading.Lock()

    def runner(task: TaskSpec) -> TaskResult:
        nonlocal in_cargo, max_concurrent_cargo
        with lock:
            in_cargo += 1
            max_concurrent_cargo = max(max_concurrent_cargo, in_cargo)
        time.sleep(0.03)
        with lock:
            in_cargo -= 1
        return TaskResult(name=task.name, status="passed", elapsed_s=0.03, returncode=0)

    tasks = (
        TaskSpec(name="clippy", cmd=("true",), lock_group="cargo"),
        TaskSpec(name="test", cmd=("true",), lock_group="cargo"),
    )
    results = run_dag(tasks, max_weight=8, runner=runner)
    assert all(r.status == "passed" for r in results)
    assert max_concurrent_cargo == 1


def test_dag_rejects_cycles_and_filter_pulls_deps() -> None:
    cyclic = (
        TaskSpec(name="a", cmd=("true",), deps=("b",)),
        TaskSpec(name="b", cmd=("true",), deps=("a",)),
    )
    with pytest.raises(ValueError, match="Cycle"):
        run_dag(cyclic, max_weight=4)

    tasks = build_tasks(
        stage="pre-push",
        cpus=16,
        cov_dir=Path("/tmp"),
        shared_pg_dsn="postgresql://postgres:pw@127.0.0.1:5432/pgdorm",
    )
    by_name = {t.name: t for t in tasks}
    selected = filter_tasks(tasks, only={"docs-a11y"})
    assert [t.name for t in selected] == ["mkdocs-build", "docs-a11y"]
    assert "coverage-combine" in by_name
    assert "sql-coverage-combine" in by_name
    assert set(by_name["sql-coverage-combine"].deps) == {
        "pytest-docs",
        "pytest-integration",
        "pytest-pgbouncer",
    }
    assert "origin-main-ancestry" in by_name
    for xdist_task in ("pytest-integration", "pytest-pgbouncer", "compat-old-examples"):
        assert "--dist=worksteal" in by_name[xdist_task].cmd
    assert "cargo-llvm-cov" in by_name
    assert "--check-base-ratchet" in by_name["cargo-llvm-cov"].cmd
    assert "rust-cov-prepare" in by_name
    assert "rust-coverage-combine" in by_name
    assert "wheel-smoke" in by_name
    wheel_smoke_cmd = " ".join(by_name["wheel-smoke"].cmd)
    assert "--no-default-features --features pyo3/extension-module,abi3t-py315" in wheel_smoke_cmd
    assert "cp314-abi3" in wheel_smoke_cmd
    assert "cp315-abi3.abi3t" in wheel_smoke_cmd
    assert "--python 3.14" in wheel_smoke_cmd
    assert "--python 3.15t" in wheel_smoke_cmd
    assert "abi3t-py315" in " ".join(by_name["cargo-clippy"].cmd)
    assert "repo-lint" in by_name
    assert by_name["archmap-fresh"].lock_group == "cargo"
    pre_commit_names = {
        t.name for t in build_tasks(stage="pre-commit", cpus=16, cov_dir=Path("/tmp"))
    }
    assert "origin-main-ancestry" not in pre_commit_names
    for pg_task in (
        "pytest-docs",
        "pytest-integration",
        "bench-regression",
        "compat-old-examples",
        "docs-fresh-db",
    ):
        assert dict(by_name[pg_task].env_overrides).get("PGDORM_TEST_DSN") == (
            "postgresql://postgres:pw@127.0.0.1:5432/pgdorm"
        )
    assert xdist_workers(4) == 2
    assert xdist_workers(8) == 4
    assert xdist_workers(32) == 8


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def test_origin_main_ancestry_task_detects_stale_branch(tmp_path: Path) -> None:
    tasks = {t.name: t for t in build_tasks(stage="pre-push", cpus=4, cov_dir=tmp_path)}
    ancestry_cmd = tasks["origin-main-ancestry"].cmd

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@pgdorm.dev")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.txt").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "c1")
    c1 = _git(repo, "rev-parse", "HEAD")

    # Without origin/main, ancestry check passes cleanly.
    res_no_ref = subprocess.run(ancestry_cmd, cwd=repo, capture_output=True, text=True, check=False)
    assert res_no_ref.returncode == 0

    # Branch ahead of origin/main passes.
    _git(repo, "update-ref", "refs/remotes/origin/main", c1)
    (repo / "a.txt").write_text("v2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "c2")
    c2 = _git(repo, "rev-parse", "HEAD")
    res_ahead = subprocess.run(ancestry_cmd, cwd=repo, capture_output=True, text=True, check=False)
    assert res_ahead.returncode == 0

    # Diverged/behind HEAD fails fast with a jj rebase hint.
    _git(repo, "checkout", "-q", c1)
    _git(repo, "update-ref", "refs/remotes/origin/main", c2)
    res_behind = subprocess.run(ancestry_cmd, cwd=repo, capture_output=True, text=True, check=False)
    assert res_behind.returncode == 1
    assert "jj rebase" in res_behind.stderr
