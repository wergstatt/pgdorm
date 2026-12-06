"""Unit tests for the parallel fail-slow DAG verifier (`tools/verify.py`)."""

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
    assert "cargo-llvm-cov" in by_name
    assert "rust-cov-prepare" in by_name
    assert "rust-coverage-combine" in by_name
    assert "wheel-smoke" in by_name
    assert "repo-lint" in by_name
    assert by_name["archmap-fresh"].lock_group == "cargo"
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
