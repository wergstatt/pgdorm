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
    "bench/worker_tradeoffs.py",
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
)

TOOL_TESTS: tuple[str, ...] = (
    "tools/test_ci_dedup.py",
    "tools/test_dist_smoke_check.py",
    "tools/test_release.py",
    "tools/test_repo_hygiene.py",
    "tools/test_compat.py",
    "tools/test_docsgen_no_wheel.py",
    "tools/test_docsgen_bench_footprint.py",
    "tools/test_docsgen_positioning.py",
    "tools/test_docsgen_prose_api.py",
    "tools/test_docsgen_schema_diff.py",
    "tools/test_docsgen_timeless.py",
    "tools/test_verify.py",
    "tools/test_archmap_constellation.py",
    "tools/test_archmap_dot.py",
    "tools/test_archmap_local_tables.py",
    "tools/test_loc_chart.py",
    "tools/test_rust_cov_check.py",
    "tools/test_rust_cov_ffi.py",
    "tools/test_impact.py",
    "tools/test_agents_status.py",
    "tools/test_ws.py",
    "tools/test_repo_lint.py",
)

SHARED_PG_TASKS: frozenset[str] = frozenset(
    {
        "pytest-docs",
        "pytest-integration",
        "bench-regression",
        "compat-old-examples",
        "docs-fresh-db",
    }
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
        TaskSpec(
            name="pyright-check",
            cmd=(*uv, "basedpyright", "examples", "tests/typing/test_pyright_surface.py"),
        ),
        TaskSpec(
            name="mypy-check",
            cmd=(*uv, "mypy", "--strict", "examples", "tests/typing/test_pyright_surface.py"),
        ),
        TaskSpec(name="repo-hygiene", cmd=(*uv, "python", "tools/repo_hygiene.py")),
        TaskSpec(name="repo-lint", cmd=(*uv, "python", "tools/repo_lint.py")),
        TaskSpec(name="lockfiles-sync", cmd=("sh", "-c", lock_cmd), rust_path=True),
        TaskSpec(name="release-tool-tests", cmd=(*uv, "pytest", *TOOL_TESTS)),
        TaskSpec(name="examples-check", cmd=(*uv, "python", "examples/_tools.py", "check")),
        TaskSpec(name="docsgen-check", cmd=(*uv, "python", "tools/docsgen", "check")),
        TaskSpec(name="mkdocs-build", cmd=(*uv, "--group", "docs", "mkdocs", "build", "--strict")),
        TaskSpec(name="cargo-fmt", cmd=("cargo", "fmt", "--all", "--", "--check"), rust_path=True),
    ]


def _cargo_tasks(deps: tuple[str, ...], *, include_cov: bool = False) -> list[TaskSpec]:
    clippy = (
        "sh",
        "-c",
        "cargo clippy --locked --workspace --all-targets -- -D warnings"
        " && cargo clippy --locked -p pgdorm-py --lib --no-default-features"
        " --features abi3t-py315 -- -D warnings",
    )
    ctest = (
        "cargo",
        "test",
        "--locked",
        "--workspace",
        "--exclude",
        "pgdorm-py",
    )
    tasks = [
        TaskSpec(
            name="cargo-clippy", cmd=clippy, deps=deps, weight=2, lock_group="cargo", rust_path=True
        ),
        TaskSpec(
            name="cargo-test", cmd=ctest, deps=deps, weight=2, lock_group="cargo", rust_path=True
        ),
    ]
    if include_cov:
        cov_cmd = (
            "uv",
            "run",
            "--no-sync",
            "python",
            "tools/rust_cov_check.py",
            "--diff-base",
            "auto",
            "--check-base-ratchet",
            "auto",
        )
        tasks.append(
            TaskSpec(
                name="cargo-llvm-cov",
                cmd=cov_cmd,
                deps=deps,
                weight=2,
                lock_group="cargo",
                rust_path=True,
            )
        )
    return tasks


def _pytest_unit_task(
    uv: tuple[str, ...],
    cov_dir: Path,
    deps: tuple[str, ...],
    *,
    full_cov: bool,
    extra_env: tuple[tuple[str, str], ...] = (),
) -> TaskSpec:
    cov_args = (
        ("--cov=pgdorm", "--cov-branch", "--cov-fail-under=0")
        if full_cov
        else ("--cov", "--cov-config=.coveragerc.unit", "--cov-branch", "--cov-fail-under=0")
    )
    return TaskSpec(
        name="pytest-unit",
        cmd=(*uv, "pytest", "-m", "unit or architecture or typing", "--check-readmes", *cov_args),
        deps=deps,
        weight=2,
        env_overrides=(("COVERAGE_FILE", str(cov_dir / "unit.cov")), *extra_env),
    )


def _origin_main_ancestry_task() -> TaskSpec:
    cmd = (
        "git fetch origin main --tags --quiet 2>/dev/null || true;"
        " if git rev-parse --verify origin/main >/dev/null 2>&1"
        " && ! git merge-base --is-ancestor origin/main HEAD; then"
        " echo 'ERROR: HEAD is behind origin/main — run `jj git fetch && jj rebase -d main`"
        " before pushing.' >&2;"
        " exit 1; fi"
    )
    return TaskSpec(name="origin-main-ancestry", cmd=("sh", "-c", cmd))


def _wheel_smoke_task(deps: tuple[str, ...]) -> TaskSpec:
    smoke_cmd = (
        'tmp=$(mktemp -d) && trap "rm -rf \\"$tmp\\"" EXIT'
        ' && uv run --no-sync maturin sdist --out "$tmp/dist"'
        ' && uv run --no-sync maturin build --locked --out "$tmp/dist"'
        " && uv run --no-sync maturin build --locked --no-default-features"
        ' --features pyo3/extension-module,abi3t-py315 --out "$tmp/dist"'
        ' && uv run --no-sync python tools/dist_smoke_check.py --dist-dir "$tmp/dist" --mode dev'
        ' && uv venv "$tmp/venv" --python 3.15'
        ' && uv pip install --python "$tmp/venv/bin/python"'
        ' "$tmp"/dist/pgdorm-*-cp315-abi3.abi3t-*.whl'
        ' && "$tmp/venv/bin/python" -c "'
        "import pathlib, sys, pgdorm, pgdorm.migrate, pgdorm.testing; "
        "assert 'pydantic' not in sys.modules; "
        "assert 'cyclopts' not in sys.modules; "
        "assert 'pytest' not in sys.modules; "
        "assert (pathlib.Path(pgdorm.__file__).parent / 'py.typed').is_file()\""
        ' && (out=$("$tmp/venv/bin/pgdorm" --help 2>&1); rc=$?; '
        'test "$rc" -eq 1 && echo "$out" | grep -q "pgdorm\\[cli\\]")'
        ' && whl=$(echo "$tmp"/dist/pgdorm-*-cp315-abi3.abi3t-*.whl)'
        ' && uv pip install --python "$tmp/venv/bin/python" "${whl}[cli]"'
        ' && "$tmp/venv/bin/pgdorm" --help >/dev/null'
        ' && uv pip install --python "$tmp/venv/bin/python" "${whl}[codegraph]"'
        ' && "$tmp/venv/bin/pgdorm-codegraph" --help >/dev/null'
        ' && if uv python find 3.14 >/dev/null 2>&1; then uv venv "$tmp/py314" --python 3.14'
        ' && uv pip install --python "$tmp/py314/bin/python" "$tmp"/dist/pgdorm-*-cp314-abi3-*.whl'
        ' && "$tmp/py314/bin/python" -c "'
        "import pathlib, sys, pgdorm, pgdorm.migrate, pgdorm.testing; "
        "assert sys.version_info[:2] == (3, 14); "
        "assert 'pydantic' not in sys.modules; "
        "assert 'cyclopts' not in sys.modules; "
        "assert 'pytest' not in sys.modules; "
        "assert (pathlib.Path(pgdorm.__file__).parent / 'py.typed').is_file()\"; fi"
        ' && if uv python find 3.15t >/dev/null 2>&1; then uv venv "$tmp/ft" --python 3.15t'
        ' && uv pip install --python "$tmp/ft/bin/python"'
        ' "$tmp"/dist/pgdorm-*-cp315-abi3.abi3t-*.whl'
        ' && "$tmp/ft/bin/python" -c "'
        'import sys, pgdorm; assert not sys._is_gil_enabled()"; fi'
    )
    return TaskSpec(
        name="wheel-smoke",
        cmd=("sh", "-c", smoke_cmd),
        deps=deps,
        weight=2,
        lock_group="cargo",
        rust_path=True,
    )


def _pg_env(
    shared_pg_dsn: str | None, shared_pg_container_id: str | None
) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    if shared_pg_dsn:
        pairs.append(("PGDORM_TEST_DSN", shared_pg_dsn))
    if shared_pg_container_id:
        pairs.append(("PGDORM_TEST_CONTAINER_ID", shared_pg_container_id))
    return tuple(pairs)


def build_tasks(
    *,
    stage: Stage,
    cpus: int,
    cov_dir: Path,
    shared_pg_dsn: str | None = None,
    shared_pg_container_id: str | None = None,
) -> tuple[TaskSpec, ...]:
    uv = ("uv", "run", "--no-sync")
    n_xdist = str(xdist_workers(cpus))
    tasks = _fast_tasks()

    if stage == "pre-commit":
        tasks.extend(_cargo_tasks(()))
        tasks.append(_pytest_unit_task(uv, cov_dir, (), full_cov=False))
        return tuple(tasks)

    maturin_dep = ("maturin-develop",)
    cov_py_deps = ("maturin-develop", "rust-cov-prepare")
    pg_env = _pg_env(shared_pg_dsn, shared_pg_container_id)
    rust_prof_env: tuple[tuple[str, str], ...] = (
        ("PYTHONPATH", str(cov_dir / "site-packages")),
        ("LLVM_PROFILE_FILE", str(cov_dir / "rust-prof" / "py-%p-%m.profraw")),
    )
    combine_cmd = (
        f"uv run --no-sync coverage combine"
        f" {cov_dir / 'unit.cov'} {cov_dir / 'docs.cov'} {cov_dir / 'integration.cov'}"
        " && uv run --no-sync coverage report --fail-under=100"
    )
    tasks.extend(
        [
            _origin_main_ancestry_task(),
            TaskSpec(name="semver-pre-push", cmd=(*uv, "python", "tools/release.py", "pre-push")),
            TaskSpec(name="compat-api", cmd=(*uv, "python", "tools/compat.py", "api")),
            TaskSpec(
                name="archmap-fresh",
                cmd=(*uv, "python", "tools/archmap", "check", "--rust"),
                weight=2,
                lock_group="cargo",
                rust_path=True,
            ),
            TaskSpec(
                name="maturin-develop",
                cmd=(*uv, "maturin", "develop"),
                weight=2,
                lock_group="cargo",
                rust_path=True,
            ),
            TaskSpec(
                name="rust-cov-prepare",
                cmd=(
                    *uv,
                    "python",
                    "tools/rust_cov_ffi.py",
                    "prepare",
                    "--work-dir",
                    str(cov_dir),
                ),
                deps=maturin_dep,
                weight=2,
                lock_group="cargo",
                rust_path=True,
            ),
            *_cargo_tasks(maturin_dep, include_cov=True),
            _wheel_smoke_task(maturin_dep),
            _pytest_unit_task(uv, cov_dir, cov_py_deps, full_cov=True, extra_env=rust_prof_env),
            TaskSpec(
                name="docs-a11y",
                cmd=(
                    "uvx",
                    "--with",
                    "cyclopts",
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
                name="pytest-integration",
                cmd=(
                    *uv,
                    "pytest",
                    "-n",
                    n_xdist,
                    "--dist=worksteal",
                    "-m",
                    "integration",
                    "--check-readmes",
                    "--cov=pgdorm",
                    "--cov-branch",
                    "--cov-fail-under=0",
                    "--pgdorm-sql-cov",
                    "--pgdorm-sql-cov-source=pgdorm",
                    "--pgdorm-sql-cov-report=term-missing",
                    f"--pgdorm-sql-cov-report=json:{cov_dir / 'sql-integration.json'}",
                ),
                deps=cov_py_deps,
                weight=3,
                env_overrides=(
                    *pg_env,
                    *rust_prof_env,
                    ("COVERAGE_FILE", str(cov_dir / "integration.cov")),
                ),
            ),
            TaskSpec(
                name="pytest-pgbouncer",
                cmd=(
                    *uv,
                    "pytest",
                    "-n",
                    n_xdist,
                    "--dist=worksteal",
                    "--pg=19",
                    "--pgbouncer",
                    "-m",
                    "integration",
                    "--check-readmes",
                    "--pgdorm-sql-cov",
                    "--pgdorm-sql-cov-source=pgdorm",
                    f"--pgdorm-sql-cov-report=json:{cov_dir / 'sql-pgbouncer.json'}",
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
                    "--pgdorm-sql-cov",
                    "--pgdorm-sql-cov-source=pgdorm",
                    f"--pgdorm-sql-cov-report=json:{cov_dir / 'sql-docs.json'}",
                ),
                deps=cov_py_deps,
                weight=2,
                env_overrides=(
                    *pg_env,
                    *rust_prof_env,
                    ("COVERAGE_FILE", str(cov_dir / "docs.cov")),
                ),
            ),
            TaskSpec(
                name="coverage-combine",
                cmd=("sh", "-c", combine_cmd),
                deps=("pytest-unit", "pytest-docs", "pytest-integration"),
                weight=1,
                env_overrides=(("COVERAGE_FILE", str(cov_dir / "combined.cov")),),
            ),
            TaskSpec(
                name="sql-coverage-combine",
                cmd=(
                    *uv,
                    "python",
                    "tools/sql_cov_combine.py",
                    str(cov_dir / "sql-docs.json"),
                    str(cov_dir / "sql-integration.json"),
                    str(cov_dir / "sql-pgbouncer.json"),
                    "--json-out",
                    str(cov_dir / "sql-combined.json"),
                    "--fail-on-unprobeable",
                ),
                deps=("pytest-docs", "pytest-integration", "pytest-pgbouncer"),
                weight=1,
            ),
            TaskSpec(
                name="rust-coverage-combine",
                cmd=(
                    *uv,
                    "python",
                    "tools/rust_cov_ffi.py",
                    "combine",
                    "--work-dir",
                    str(cov_dir),
                ),
                deps=("rust-cov-prepare", "pytest-unit", "pytest-docs", "pytest-integration"),
                weight=1,
                rust_path=True,
            ),
            TaskSpec(
                name="bench-regression",
                cmd=(*uv, "python", "-m", "bench.check"),
                deps=maturin_dep,
                weight=2,
                env_overrides=pg_env,
            ),
            TaskSpec(
                name="compat-old-examples",
                cmd=(
                    *uv,
                    "python",
                    "tools/compat.py",
                    "old-examples",
                    "-q",
                    "-n",
                    n_xdist,
                    "--dist=worksteal",
                ),
                deps=maturin_dep,
                weight=2,
                env_overrides=pg_env,
            ),
            TaskSpec(
                name="docs-fresh-db",
                cmd=(*uv, "python", "tools/docs_fresh_db_check.py"),
                deps=maturin_dep,
                weight=2,
                env_overrides=pg_env,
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
