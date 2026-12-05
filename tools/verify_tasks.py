"""Task catalog and resource weights for the parallel DAG verifier (`tools/verify.py`)."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

TY_TARGETS: tuple[str, ...] = (
    "python",
    "tests",
    "examples",
    "tools",
    "bench/check.py",
    "bench/footprint.py",
    "bench/footprint_contenders.py",
    "bench/run.py",
    "bench/worker.py",
    "bench/worker_stay.py",
    "bench/worker_workflows.py",
    "bench/profile.py",
    "bench/proxy.py",
    "bench/base.py",
    "bench/dataset.py",
    "bench/stay_graph.py",
    "bench/metrics.py",
    "bench/server_counters.py",
    "bench/adapters/pgdorm_adapter.py",
    "bench/adapters/stay_pgdorm.py",
    "bench/adapters/workflow_pgdorm.py",
    "bench/orm_benchmarks/pgdorm_bench.py",
)

TOOL_TESTS: tuple[str, ...] = (
    "tools/test_release.py",
    "tools/test_repo_hygiene.py",
    "tools/test_compat.py",
    "tools/test_docsgen_no_wheel.py",
    "tools/test_docsgen_bench_footprint.py",
    "tools/test_docsgen_prose_api.py",
    "tools/test_docsgen_schema_diff.py",
    "tools/test_docsgen_timeless.py",
    "tools/test_verify.py",
    "tools/test_archmap_local_tables.py",
)

type Stage = Literal["pre-commit", "pre-push"]


@dataclass(frozen=True, kw_only=True, slots=True)
class TaskSpec:
    name: str
    cmd: tuple[str, ...]
    deps: tuple[str, ...] = ()
    weight: int = 1
    lock_group: str | None = None
    env_overrides: tuple[tuple[str, str], ...] = ()
    rust_path: bool = False


def xdist_workers(cpus: int) -> int:
    return max(2, min(8, cpus // 2))


def _fast_tasks() -> list[TaskSpec]:
    uv = ("uv", "run", "--no-sync")
    ruff_dirs = ("python", "tests", "examples", "tools", "bench")
    lock_cmd = (
        "uv lock --check"
        " && uv sync --dry-run --locked --no-install-project --no-build --all-groups"
        " --python-platform x86_64-manylinux_2_40"
        " && uv sync --dry-run --locked --no-install-project --no-build --all-groups"
        " && cargo metadata --locked --format-version 1 > /dev/null"
    )
    return [
        TaskSpec(name="ruff-check", cmd=(*uv, "ruff", "check", *ruff_dirs)),
        TaskSpec(name="ruff-format", cmd=(*uv, "ruff", "format", "--check", *ruff_dirs)),
        TaskSpec(
            name="ty-check",
            cmd=(*uv, "ty", "check", "--error", "unused-ignore-comment", *TY_TARGETS),
            weight=2,
        ),
        TaskSpec(name="repo-hygiene", cmd=(*uv, "python", "tools/repo_hygiene.py")),
        TaskSpec(name="lockfiles-sync", cmd=("sh", "-c", lock_cmd), rust_path=True),
        TaskSpec(name="release-tool-tests", cmd=(*uv, "pytest", *TOOL_TESTS)),
        TaskSpec(name="examples-check", cmd=(*uv, "python", "examples/_tools.py", "check")),
        TaskSpec(name="mkdocs-build", cmd=(*uv, "--group", "docs", "mkdocs", "build", "--strict")),
        TaskSpec(name="cargo-fmt", cmd=("cargo", "fmt", "--all", "--", "--check"), rust_path=True),
    ]


def _cargo_tasks(deps: tuple[str, ...]) -> list[TaskSpec]:
    clippy = ("cargo", "clippy", "--locked", "--workspace", "--all-targets", "--", "-D", "warnings")
    ctest = ("cargo", "test", "--locked", "--workspace", "--exclude", "pgdorm-py")
    return [
        TaskSpec(
            name="cargo-clippy", cmd=clippy, deps=deps, weight=2, lock_group="cargo", rust_path=True
        ),
        TaskSpec(
            name="cargo-test", cmd=ctest, deps=deps, weight=2, lock_group="cargo", rust_path=True
        ),
    ]


def _pytest_unit_task(uv: tuple[str, ...], cov_dir: Path, deps: tuple[str, ...]) -> TaskSpec:
    return TaskSpec(
        name="pytest-unit",
        cmd=(
            *uv,
            "pytest",
            "-m",
            "unit or architecture or typing",
            "--check-readmes",
            "--cov",
            "--cov-config=.coveragerc.unit",
            "--cov-branch",
            "--cov-fail-under=100",
        ),
        deps=deps,
        weight=2,
        env_overrides=(("COVERAGE_FILE", str(cov_dir / "unit.cov")),),
    )


def build_tasks(*, stage: Stage, cpus: int, cov_dir: Path) -> tuple[TaskSpec, ...]:
    uv = ("uv", "run", "--no-sync")
    n_xdist = str(xdist_workers(cpus))
    tasks = _fast_tasks()

    if stage == "pre-commit":
        tasks.extend(_cargo_tasks(()))
        tasks.append(_pytest_unit_task(uv, cov_dir, ()))
        return tuple(tasks)

    # In `pre-push`, build the editable extension first in the cargo lane so all 6 PG-backed
    # suites launch immediately while `cargo-clippy` and `cargo-test` run concurrently.
    maturin_dep = ("maturin-develop",)
    tasks.extend(
        [
            TaskSpec(name="semver-pre-push", cmd=(*uv, "python", "tools/release.py", "pre-push")),
            TaskSpec(name="compat-api", cmd=(*uv, "python", "tools/compat.py", "api")),
            TaskSpec(
                name="archmap-fresh",
                cmd=(*uv, "python", "tools/archmap", "check", "--rust"),
                weight=2,
                rust_path=True,
            ),
            TaskSpec(
                name="maturin-develop",
                cmd=(*uv, "maturin", "develop"),
                weight=2,
                lock_group="cargo",
                rust_path=True,
            ),
            *_cargo_tasks(maturin_dep),
            _pytest_unit_task(uv, cov_dir, maturin_dep),
            TaskSpec(
                name="docs-a11y",
                cmd=(
                    "uvx",
                    "--with",
                    "playwright",
                    "--with",
                    "axe-playwright-python",
                    "python",
                    "tools/docs_a11y_check.py",
                ),
                deps=("mkdocs-build",),
                weight=2,
            ),
            TaskSpec(
                name="pytest-core",
                cmd=(
                    *uv,
                    "pytest",
                    "-n",
                    n_xdist,
                    "-m",
                    "not docs",
                    "--check-readmes",
                    "--cov=pgdorm",
                    "--cov-branch",
                    "--cov-fail-under=100",
                ),
                deps=maturin_dep,
                weight=3,
                env_overrides=(("COVERAGE_FILE", str(cov_dir / "core.cov")),),
            ),
            TaskSpec(
                name="pytest-pgbouncer",
                cmd=(
                    *uv,
                    "pytest",
                    "-n",
                    n_xdist,
                    "--pg=18",
                    "--pgbouncer",
                    "-m",
                    "not docs",
                    "--check-readmes",
                ),
                deps=maturin_dep,
                weight=3,
            ),
            TaskSpec(
                name="pytest-docs",
                cmd=(
                    *uv,
                    "pytest",
                    "-m",
                    "docs",
                    "--cov=pgdorm",
                    "--cov-branch",
                    "--cov-fail-under=0",
                ),
                deps=maturin_dep,
                weight=2,
                env_overrides=(("COVERAGE_FILE", str(cov_dir / "docs.cov")),),
            ),
            TaskSpec(
                name="bench-regression",
                cmd=(*uv, "python", "-m", "bench.check"),
                deps=maturin_dep,
                weight=2,
            ),
            TaskSpec(
                name="compat-old-examples",
                cmd=(*uv, "python", "tools/compat.py", "old-examples", "-q", "-n", n_xdist),
                deps=maturin_dep,
                weight=2,
            ),
            TaskSpec(
                name="docs-fresh-db",
                cmd=(*uv, "python", "tools/docs_fresh_db_check.py"),
                deps=maturin_dep,
                weight=2,
            ),
        ]
    )
    return tuple(tasks)


def filter_tasks(
    tasks: Sequence[TaskSpec],
    *,
    only: set[str] | None = None,
    skip: set[str] | None = None,
) -> tuple[TaskSpec, ...]:
    by_name = {t.name: t for t in tasks}
    unknown = ((only or set()) | (skip or set())) - set(by_name)
    if unknown:
        raise ValueError(f"Unknown verification task(s): {sorted(unknown)}")
    selected = set(by_name) if only is None else _expand_deps(only, by_name)
    if skip:
        selected -= skip
    return tuple(
        TaskSpec(
            name=t.name,
            cmd=t.cmd,
            deps=tuple(d for d in t.deps if d in selected),
            weight=t.weight,
            lock_group=t.lock_group,
            env_overrides=t.env_overrides,
            rust_path=t.rust_path,
        )
        for t in tasks
        if t.name in selected
    )


def _expand_deps(roots: set[str], by_name: dict[str, TaskSpec]) -> set[str]:
    selected: set[str] = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        if cur not in selected:
            selected.add(cur)
            stack.extend(by_name[cur].deps)
    return selected
