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
    in_group = 0
    max_concurrent = 0
    lock = threading.Lock()

    def runner(task: TaskSpec) -> TaskResult:
        nonlocal in_group, max_concurrent
        with lock:
            in_group += 1
            max_concurrent = max(max_concurrent, in_group)
        time.sleep(0.03)
        with lock:
            in_group -= 1
        return TaskResult(name=task.name, status="passed", elapsed_s=0.03, returncode=0)

    tasks = (
        TaskSpec(name="job-a", cmd=("true",), lock_group="serial"),
        TaskSpec(name="job-b", cmd=("true",), lock_group="serial"),
    )
    results = run_dag(tasks, max_weight=8, runner=runner)
    assert all(r.status == "passed" for r in results)
    assert max_concurrent == 1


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
    assert "typer" in by_name["docs-a11y"].cmd
    assert "cyclopts" not in by_name["docs-a11y"].cmd
    assert "coverage-combine" in by_name
    assert "sql-coverage-combine" in by_name
    assert set(by_name["sql-coverage-combine"].deps) == {
        "pytest-docs",
        "pytest-integration",
        "pytest-pgbouncer",
    }
    assert "origin-main-ancestry" in by_name
    for xdist_task in (
        "pytest-docs",
        "pytest-integration",
        "pytest-pgbouncer",
        "compat-old-examples",
    ):
        assert "--dist=worksteal" in by_name[xdist_task].cmd
    assert not any(
        t.name.startswith(("cargo-", "rust-", "maturin-")) or t.lock_group == "cargo" for t in tasks
    )
    assert "wheel-smoke" in by_name
    wheel_smoke_cmd = " ".join(by_name["wheel-smoke"].cmd)
    assert "uv build" in wheel_smoke_cmd
    assert "py3-none-any.whl" in wheel_smoke_cmd
    assert "--python 3.14" in wheel_smoke_cmd
    assert "--python 3.15t" in wheel_smoke_cmd
    assert "repo-lint" in by_name
    assert by_name["archmap-fresh"].lock_group is None
    assert "--rust" not in by_name["archmap-fresh"].cmd
    pre_commit_names = {
        t.name for t in build_tasks(stage="pre-commit", cpus=16, cov_dir=Path("/tmp"))
    }
    assert "origin-main-ancestry" not in pre_commit_names
    assert not any(name.startswith(("cargo-", "rust-")) for name in pre_commit_names)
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
    assert by_name["release-tool-tests"].inputs == ("tools", "pyproject.toml")


def test_verify_input_cache_skips_unchanged_and_reruns_on_change(tmp_path: Path) -> None:
    (tmp_path / "tools").mkdir()
    src = tmp_path / "tools" / "demo.py"
    src.write_text("x = 1\n", encoding="utf-8")
    cache_file = tmp_path / ".pytest_cache" / "verify_cache.json"
    runs: list[str] = []

    def runner(task: TaskSpec) -> TaskResult:
        runs.append(task.name)
        return TaskResult(name=task.name, status="passed", elapsed_s=0.05, returncode=0)

    tasks = (TaskSpec(name="tool-check", cmd=("true",), inputs=("tools",)),)
    r1 = run_dag(tasks, max_weight=2, runner=runner, cache_path=cache_file, repo_root=tmp_path)
    assert runs == ["tool-check"]
    assert r1[0].output == ""

    # Second run with unchanged inputs skips execution via local cache
    r2 = run_dag(tasks, max_weight=2, runner=runner, cache_path=cache_file, repo_root=tmp_path)
    assert runs == ["tool-check"]
    assert r2[0].output == "cached (inputs unchanged)"

    # Modifying input file invalidates cache and re-runs
    src.write_text("x = 222\n", encoding="utf-8")
    r3 = run_dag(tasks, max_weight=2, runner=runner, cache_path=cache_file, repo_root=tmp_path)
    assert runs == ["tool-check", "tool-check"]
    assert r3[0].output == ""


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
