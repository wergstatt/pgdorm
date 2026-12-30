"""Parallel fail-slow DAG verifier for `pgdorm` (`pre-commit` & `pre-push` gates).

Usage:
    uv run --no-sync python tools/verify.py --stage pre-push
    uv run --no-sync python tools/verify.py --stage pre-commit
    uv run --no-sync python tools/verify.py --stage pre-push --jobs 16 --only pytest-core,docs-a11y
"""

import contextlib
import hashlib
import json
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

from cli_runner import run_typer_app
from verify_tasks import SHARED_PG_TASKS, TaskSpec, build_tasks, filter_tasks, xdist_workers

REPO_ROOT = Path(__file__).resolve().parent.parent
_CACHE_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".jj",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "site",
        "dist",
    }
)


def _iter_input_files(root: Path, inputs: Sequence[str]) -> list[Path]:
    found: list[Path] = []
    for rel in inputs:
        p = root / rel
        if p.is_file():
            found.append(p)
        elif p.is_dir():
            for child in p.rglob("*"):
                if child.is_file() and not any(part in _CACHE_SKIP_DIRS for part in child.parts):
                    found.append(child)
    return sorted(set(found))


def compute_task_fingerprint(root: Path, task: TaskSpec) -> str:
    """Compute a deterministic input-file + command SHA-256 fingerprint for local skip caching."""
    if not task.inputs:
        return ""
    h = hashlib.sha256()
    h.update(
        json.dumps(
            {"cmd": list(task.cmd), "env": list(task.env_overrides)}, sort_keys=True
        ).encode()
    )
    for p in _iter_input_files(root, task.inputs):
        try:
            st = p.stat()
        except OSError:
            continue
        rel = p.relative_to(root).as_posix()
        h.update(f"\n{rel}:{st.st_size}:{st.st_mtime_ns}".encode())
    return h.hexdigest()


def _load_verify_cache(path: Path | None) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except OSError, ValueError:
        return {}


def _save_verify_cache(path: Path | None, data: dict[str, str]) -> None:
    if path is None:
        return
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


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


def _wrap_cached_runner(
    runner: TaskRunner, cache_data: dict[str, str], fps: dict[str, str]
) -> TaskRunner:
    def cached_runner(task: TaskSpec) -> TaskResult:
        fp = fps.get(task.name, "")
        if fp and cache_data.get(task.name) == fp:
            return TaskResult(
                name=task.name,
                status="passed",
                elapsed_s=0.0,
                returncode=0,
                output="cached (inputs unchanged)",
            )
        return runner(task)

    return cached_runner


def _prepare_dag_cache(
    tasks: Sequence[TaskSpec],
    runner: TaskRunner,
    cache_path: Path | None,
    repo_root: Path,
) -> tuple[TaskRunner, dict[str, str], dict[str, str]]:
    if cache_path is None:
        return runner, {}, {}
    cache_data = _load_verify_cache(cache_path)
    fps = {t.name: compute_task_fingerprint(repo_root, t) for t in tasks if t.inputs}
    return _wrap_cached_runner(runner, cache_data, fps), cache_data, fps


def run_dag(
    tasks: Sequence[TaskSpec],
    *,
    max_weight: int,
    fail_fast: bool = False,
    runner: TaskRunner = _run_subprocess,
    on_result: Callable[[TaskResult], None] | None = None,
    cache_path: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> list[TaskResult]:
    _validate_dag(tasks)
    eff_runner, cache_data, fps = _prepare_dag_cache(tasks, runner, cache_path, repo_root)
    pending: dict[str, TaskSpec] = {t.name: t for t in tasks}
    results: dict[str, TaskResult] = {}
    running: dict[Future[TaskResult], TaskSpec] = {}
    active_locks: set[str] = set()
    used_weight = 0
    aborted = False

    def record(res: TaskResult) -> None:
        results[res.name] = res
        if res.status == "passed" and (fp := fps.get(res.name)):
            cache_data[res.name] = fp
        if on_result is not None:
            on_result(res)

    with ThreadPoolExecutor(max_workers=max(1, min(len(tasks) or 1, max_weight))) as pool:
        while pending or running:
            _skip_blocked(pending, results, aborted, record)
            used_weight = _launch_ready(
                pool, eff_runner, pending, results, running, active_locks, used_weight, max_weight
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

    _save_verify_cache(cache_path, cache_data)
    return [results[t.name] for t in tasks]


def _print_result(res: TaskResult) -> None:
    tag = (
        "CACH"
        if res.status == "passed" and res.output == "cached (inputs unchanged)"
        else {
            "passed": "PASS",
            "failed": "FAIL",
            "skipped": "SKIP",
        }[res.status]
    )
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
    no_cache: Annotated[
        bool, typer.Option("--no-cache", help="Disable local input-hash task skip cache.")
    ] = False,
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
            use_cache = not no_cache and not os.environ.get("CI")
            cache_file = (REPO_ROOT / ".pytest_cache" / "verify_cache.json") if use_cache else None
            t0 = time.monotonic()
            results = run_dag(
                tasks,
                max_weight=max(3, cpus),
                fail_fast=fail_fast,
                on_result=_print_result,
                cache_path=cache_file,
            )
            rc = _print_summary(results, time.monotonic() - t0)
            if rc != 0:
                raise typer.Exit(rc)


def main(argv: Sequence[str] | None = None) -> int:
    return run_typer_app(_APP, argv)


if __name__ == "__main__":
    raise SystemExit(main())
