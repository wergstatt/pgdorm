"""Parallel fail-slow DAG verifier for `pgdorm` (`pre-commit` & `pre-push` gates).

Usage:
    uv run --no-sync python tools/verify.py --stage pre-push
    uv run --no-sync python tools/verify.py --stage pre-commit
    uv run --no-sync python tools/verify.py --stage pre-push --jobs 16 --only pytest-core,docs-a11y
"""

import contextlib
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol, runtime_checkable

import typer

from verify_tasks import SHARED_PG_TASKS, TaskSpec, build_tasks, filter_tasks, xdist_workers

REPO_ROOT = Path(__file__).resolve().parent.parent

type TaskStatus = Literal["passed", "failed", "skipped"]


@dataclass(frozen=True, kw_only=True, slots=True)
class TaskResult:
    name: str
    status: TaskStatus
    elapsed_s: float
    returncode: int
    output: str = ""


type TaskRunner = Callable[[TaskSpec], TaskResult]


def _run_subprocess(task: TaskSpec) -> TaskResult:
    env = os.environ.copy()
    for key, val in task.env_overrides:
        env[key] = val
    t0 = time.monotonic()
    proc = subprocess.run(
        task.cmd,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    elapsed = time.monotonic() - t0
    status: TaskStatus = "passed" if proc.returncode == 0 else "failed"
    return TaskResult(
        name=task.name,
        status=status,
        elapsed_s=elapsed,
        returncode=proc.returncode,
        output=proc.stdout,
    )


def _validate_dag(tasks: Sequence[TaskSpec]) -> None:
    by_name = {t.name: t for t in tasks}
    state: dict[str, int] = {}

    def visit(name: str) -> None:
        cur = state.get(name, 0)
        if cur == 1:
            raise ValueError(f"Cycle detected in verification DAG involving {name!r}")
        if cur == 2:
            return
        state[name] = 1
        for dep in by_name[name].deps:
            if dep not in by_name:
                raise ValueError(f"Task {name!r} depends on unknown task {dep!r}")
            visit(dep)
        state[name] = 2

    for t in tasks:
        visit(t.name)


def _can_launch(
    task: TaskSpec, active_locks: set[str], used_weight: int, max_weight: int, running_count: int
) -> bool:
    if task.lock_group is not None and task.lock_group in active_locks:
        return False
    return running_count == 0 or used_weight + task.weight <= max_weight


def _select_ready(
    pending: dict[str, TaskSpec],
    results: dict[str, TaskResult],
    active_locks: set[str],
    used_weight: int,
    max_weight: int,
    running_count: int,
) -> list[TaskSpec]:
    ready = [t for t in pending.values() if all(d in results for d in t.deps)]
    ready.sort(key=lambda t: (-t.weight, t.name))
    chosen: list[TaskSpec] = []
    cur_weight = used_weight
    cur_locks = set(active_locks)
    for task in ready:
        if not _can_launch(task, cur_locks, cur_weight, max_weight, running_count + len(chosen)):
            continue
        chosen.append(task)
        cur_weight += task.weight
        if task.lock_group is not None:
            cur_locks.add(task.lock_group)
    return chosen


def _skip_blocked(
    pending: dict[str, TaskSpec],
    results: dict[str, TaskResult],
    aborted: bool,
    record: Callable[[TaskResult], None],
) -> None:
    for name in list(pending):
        failed_dep = next(
            (d for d in pending[name].deps if d in results and results[d].status != "passed"),
            None,
        )
        if not aborted and failed_dep is None:
            continue
        reason = (
            f"skipped: prerequisite {failed_dep!r} failed" if failed_dep else "skipped: --fail-fast"
        )
        del pending[name]
        record(TaskResult(name=name, status="skipped", elapsed_s=0.0, returncode=0, output=reason))


def _launch_ready(
    pool: ThreadPoolExecutor,
    runner: TaskRunner,
    pending: dict[str, TaskSpec],
    results: dict[str, TaskResult],
    running: dict[Future[TaskResult], TaskSpec],
    active_locks: set[str],
    used_weight: int,
    max_weight: int,
) -> int:
    for task in _select_ready(
        pending, results, active_locks, used_weight, max_weight, len(running)
    ):
        del pending[task.name]
        used_weight += task.weight
        if task.lock_group is not None:
            active_locks.add(task.lock_group)
        running[pool.submit(runner, task)] = task
    return used_weight


def run_dag(
    tasks: Sequence[TaskSpec],
    *,
    max_weight: int,
    fail_fast: bool = False,
    runner: TaskRunner = _run_subprocess,
    on_result: Callable[[TaskResult], None] | None = None,
) -> list[TaskResult]:
    _validate_dag(tasks)
    pending: dict[str, TaskSpec] = {t.name: t for t in tasks}
    results: dict[str, TaskResult] = {}
    running: dict[Future[TaskResult], TaskSpec] = {}
    active_locks: set[str] = set()
    used_weight = 0
    aborted = False

    def record(res: TaskResult) -> None:
        results[res.name] = res
        if on_result is not None:
            on_result(res)

    with ThreadPoolExecutor(max_workers=max(1, min(len(tasks) or 1, max_weight))) as pool:
        while pending or running:
            _skip_blocked(pending, results, aborted, record)
            used_weight = _launch_ready(
                pool, runner, pending, results, running, active_locks, used_weight, max_weight
            )
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for fut in done:
                task = running.pop(fut)
                used_weight -= task.weight
                active_locks.discard(task.lock_group or "")
                res = fut.result()
                record(res)
                aborted = aborted or (fail_fast and res.status == "failed")

    return [results[t.name] for t in tasks]


def _print_result(res: TaskResult) -> None:
    tag = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIP"}[res.status]
    print(f"[{tag} {res.elapsed_s:5.1f}s] {res.name}", flush=True)


def _print_summary(results: Sequence[TaskResult], wall_s: float) -> int:
    total_cpu_s = sum(r.elapsed_s for r in results)
    speedup = (total_cpu_s / wall_s) if wall_s > 0 else 1.0
    failed = [r for r in results if r.status == "failed"]
    skipped = [r for r in results if r.status == "skipped"]
    passed = [r for r in results if r.status == "passed"]
    print(
        f"\nSummary: {len(passed)} passed, {len(failed)} failed, {len(skipped)} skipped "
        f"in {wall_s:.1f}s wall ({total_cpu_s:.1f}s task-sum, {speedup:.2f}x parallelism)."
    )
    if failed:
        print("\n=== FAILURE DETAILS ===", file=sys.stderr)
        for res in failed:
            print(
                f"\n--- {res.name} (exit {res.returncode}, {res.elapsed_s:.1f}s) ---",
                file=sys.stderr,
            )
            print(res.output.rstrip(), file=sys.stderr)
        return 1
    return 0


_APP = typer.Typer(
    name="tools/verify.py",
    help="Parallel fail-slow DAG verifier for pgdorm.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


_SHARED_PG_BOOTSTRAP = """
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pgdorm_rls_user') THEN
        CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bench_rls_user') THEN
        CREATE ROLE bench_rls_user NOLOGIN NOBYPASSRLS;
    END IF;
    GRANT pg_read_all_data, pg_write_all_data TO pgdorm_rls_user;
    GRANT pg_read_all_data, pg_write_all_data TO bench_rls_user;
    ALTER DEFAULT PRIVILEGES FOR ROLE postgres
        GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO pgdorm_rls_user;
    ALTER DEFAULT PRIVILEGES FOR ROLE postgres
        GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO bench_rls_user;
    IF NOT EXISTS (SELECT 1 FROM pg_foreign_data_wrapper WHERE fdwname = 'pgdorm_noop_fdw') THEN
        CREATE FOREIGN DATA WRAPPER pgdorm_noop_fdw;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_foreign_server WHERE srvname = 'pgdorm_noop_srv') THEN
        CREATE SERVER pgdorm_noop_srv FOREIGN DATA WRAPPER pgdorm_noop_fdw;
    END IF;
END $$;
""".strip()


class _WrappedContainer(Protocol):
    @property
    def id(self) -> str | None: ...


@runtime_checkable
class _DockerPgContainer(Protocol):
    def exec(self, command: list[str]) -> tuple[int, bytes | str]: ...
    def get_wrapped_container(self) -> _WrappedContainer: ...
    def get_container_host_ip(self) -> str: ...
    def get_exposed_port(self, port: int) -> int | str: ...


@contextlib.contextmanager
def _shared_pg_server(needed: bool) -> Generator[tuple[str | None, str | None]]:
    if not needed:
        yield None, None
        return
    if existing := os.environ.get("PGDORM_TEST_DSN"):
        yield existing, os.environ.get("PGDORM_TEST_CONTAINER_ID") or None
        return

    from pgdorm.testing import postgres_container  # noqa: PLC0415

    cmd = (
        "postgres -c shared_preload_libraries=pg_stat_statements "
        "-c pg_stat_statements.track=all -c pg_stat_statements.max=20000 "
        "-c fsync=off -c synchronous_commit=off -c full_page_writes=off"
    )
    with postgres_container(image="postgres:19-alpine", command=cmd) as ctr:
        if not isinstance(ctr, _DockerPgContainer):
            raise TypeError(f"Unsupported PostgreSQL container handle: {type(ctr).__name__}")
        for db, sql in (
            ("pgdorm", _SHARED_PG_BOOTSTRAP),
            ("postgres", "CREATE DATABASE pgdorm_template TEMPLATE pgdorm;"),
        ):
            code, out = ctr.exec(
                ["psql", "-U", "postgres", "-d", db, "-v", "ON_ERROR_STOP=1", "-c", sql]
            )
            if code != 0:
                msg = out.decode("utf-8", errors="replace") if isinstance(out, bytes) else str(out)
                raise RuntimeError(f"Failed bootstrapping shared PG container ({db}): {msg}")
        dsn = (
            f"postgresql://postgres:pgdorm_test_password@"
            f"{ctr.get_container_host_ip()}:{ctr.get_exposed_port(5432)}/pgdorm"
        )
        yield dsn, str(ctr.get_wrapped_container().id)


@_APP.command()
def _run_cli(
    *,
    stage: Annotated[
        Literal["pre-commit", "pre-push"],
        typer.Option("--stage", help="Verification stage to run."),
    ] = "pre-push",
    jobs: Annotated[int, typer.Option("-j", "--jobs", help="Weight budget (default: CPUs).")] = 0,
    fail_fast: Annotated[
        bool, typer.Option("--fail-fast", help="Stop launching new tasks on fail.")
    ] = False,
    only: Annotated[
        str, typer.Option("--only", help="Comma-separated task names (pulls in deps).")
    ] = "",
    skip: Annotated[str, typer.Option("--skip", help="Comma-separated task names to omit.")] = "",
) -> None:
    cpus = jobs if jobs > 0 else (os.cpu_count() or 4)
    only_set = {s.strip() for s in only.split(",") if s.strip()} or None
    skip_set = {s.strip() for s in skip.split(",") if s.strip()} or None
    with tempfile.TemporaryDirectory(prefix="pgdorm-verify-cov-") as tmp:
        cov_dir = Path(tmp)
        try:
            probe = filter_tasks(
                build_tasks(stage=stage, cpus=cpus, cov_dir=cov_dir), only=only_set, skip=skip_set
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            raise typer.Exit(2) from exc
        need_pg = stage == "pre-push" and any(t.name in SHARED_PG_TASKS for t in probe)
        with _shared_pg_server(need_pg) as (pg_dsn, pg_cid):
            tasks = filter_tasks(
                build_tasks(
                    stage=stage,
                    cpus=cpus,
                    cov_dir=cov_dir,
                    shared_pg_dsn=pg_dsn,
                    shared_pg_container_id=pg_cid,
                ),
                only=only_set,
                skip=skip_set,
            )
            print(
                f"Running {len(tasks)} {stage} task(s) in parallel DAG (budget={cpus} cores, "
                f"xdist=-n {xdist_workers(cpus)}, fail-slow={not fail_fast})...",
                flush=True,
            )
            t0 = time.monotonic()
            results = run_dag(
                tasks, max_weight=max(3, cpus), fail_fast=fail_fast, on_result=_print_result
            )
            rc = _print_summary(results, time.monotonic() - t0)
            if rc != 0:
                raise typer.Exit(rc)


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(_APP)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=_APP.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
