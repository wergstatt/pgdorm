"""Orchestrator executing upstream `tortoise/orm-benchmarks` verbatim alongside `pgdorm` on PG 18.

Upstream peer ORM benchmarks (`tortoise`, `sqlalchemy_async`, `sqlmodel`, `piccolo`, `django`,
`peewee`) are cloned directly from https://github.com/tortoise/orm-benchmarks.git so upstream
improvements to peer ORMs flow in automatically without duplicating peer code in this repo.

Usage:
    uv run --no-sync python -m bench.orm_benchmarks.run
    uv run --no-sync python -m bench.orm_benchmarks.run --iterations 1000 --concurrents 10
"""

import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import psycopg
from cyclopts import App, Parameter

from bench.run import cpu_model, pg_server_version, ram_gb, vcs_revision
from pgdorm.testing import postgres_container

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_OUTPUT = REPO_ROOT / "bench" / "orm_benchmarks_results.json"
UPSTREAM_REPO_URL = "https://github.com/tortoise/orm-benchmarks.git"

TEST_ORDER: tuple[str, ...] = ("test_1", "test_2", "test_3")
TEST_NUM: dict[str, str] = {"test_1": "1", "test_2": "2", "test_3": "3"}
OP_ORDER: tuple[str, ...] = ("A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K")

CONTENDER_ORDER: tuple[str, ...] = (
    "pgdorm",
    "tortoise",
    "piccolo",
    "django",
    "peewee",
    "sqlalchemy_async",
    "sqlmodel",
)

CONTENDER_META: dict[str, tuple[str, str, bool]] = {
    # key -> (display_label, driver, is_async)
    "pgdorm": ("pgdorm", "pgdorm-wire (Rust)", True),
    "tortoise": ("Tortoise ORM", "asyncpg", True),
    "piccolo": ("Piccolo ORM", "asyncpg", True),
    "django": ("Django ORM", "psycopg3", False),
    "peewee": ("Peewee", "psycopg3", False),
    "sqlalchemy_async": ("SQLAlchemy 2 (async)", "asyncpg", True),
    "sqlmodel": ("SQLModel", "asyncpg", True),
}

_LINE_RE = re.compile(r"^[^,]+,\s*([A-K]):\s*[^:]+:\s*([0-9]+(?:\.[0-9]+)?)\s*$")

_PEEWEE4_SHIM = (
    "import playhouse.sqlite_ext, playhouse.postgres_ext, peewee, runpy, sys\n"
    "playhouse.sqlite_ext.SqliteExtDatabase = getattr("
    "playhouse.sqlite_ext, 'SqliteExtDatabase', peewee.SqliteDatabase)\n"
    "_orig = playhouse.postgres_ext.PostgresqlExtDatabase.__init__\n"
    "def _patched(self, *a, **kw):\n"
    "    kw.setdefault('prefer_psycopg3', True)\n"
    "    return _orig(self, *a, **kw)\n"
    "playhouse.postgres_ext.PostgresqlExtDatabase.__init__ = _patched\n"
    "for mod in sys.argv[1:]:\n"
    "    runpy.run_module(mod, run_name='__main__')\n"
)


def _geomean(values: list[float]) -> float:
    positive = [max(v, 1e-6) for v in values]
    return math.exp(math.fsum(math.log(v) for v in positive) / len(positive))


_LIB_VERSION_SPECS: frozendict[str, tuple[str, str]] = frozendict(
    {
        "pgdorm": ("pgdorm", "__version__"),
        "tortoise": ("tortoise", "__version__"),
        "piccolo": ("piccolo", "__VERSION__"),
        "peewee": ("peewee", "__version__"),
        "sqlalchemy_async": ("sqlalchemy", "__version__"),
        "sqlmodel": ("sqlmodel", "__version__"),
    }
)


def _lib_version(key: str) -> str:
    import importlib

    if key == "django":
        import django

        return django.get_version()
    if spec := _LIB_VERSION_SPECS.get(key):
        mod_name, attr = spec
        return str(getattr(importlib.import_module(mod_name), attr))
    return "unknown"


def _parse_output(stdout: str) -> dict[str, float]:
    ops: dict[str, float] = {}
    for line in stdout.splitlines():
        m = _LINE_RE.match(line.strip())
        if m:
            ops[m.group(1)] = round(float(m.group(2)), 2)
    return ops


def _reset_tbench(admin_dsn: str) -> None:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS tbench WITH (FORCE)")
        conn.execute("CREATE DATABASE tbench")


def _run_contender_test(
    key: str,
    upstream_bench_dir: Path,
    *,
    admin_dsn: str,
    password: str,
    pg_port: str,
    test_num: str,
    iterations: int,
    concurrents: int,
) -> dict[str, float]:
    _reset_tbench(admin_dsn)
    env = os.environ.copy()
    env.update(
        {
            "DBTYPE": "postgres",
            "PASSWORD": password,
            "PGPORT": pg_port,
            "TEST": test_num,
            "ITERATIONS": str(iterations),
            "CONCURRENTS": str(concurrents),
            "PYTHONUNBUFFERED": "1",
        }
    )

    if key == "pgdorm":
        env["PYTHONPATH"] = str(REPO_ROOT)
        r = subprocess.run(
            [sys.executable, "-m", "bench.orm_benchmarks.pgdorm_bench"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return _parse_output(r.stdout)

    if key in ("tortoise", "piccolo", "sqlalchemy_async", "sqlmodel"):
        cwd = upstream_bench_dir / key
        r = subprocess.run(
            [sys.executable, "-m", "bench"],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return _parse_output(r.stdout)

    if key == "django":
        cwd = upstream_bench_dir / "django"
        dj_env = {**env, "DJANGO_SETTINGS_MODULE": "simple.settings"}
        subprocess.run(
            [sys.executable, "manage-simple.py", "migrate", "-v", "0"],
            cwd=cwd,
            env=dj_env,
            capture_output=True,
            text=True,
            check=True,
        )
        out_parts: list[str] = []
        for letter in "abcdefghijk":
            r = subprocess.run(
                [sys.executable, "-m", f"simple.test_{letter}"],
                cwd=cwd,
                env=dj_env,
                capture_output=True,
                text=True,
                check=True,
            )
            out_parts.append(r.stdout)
        return _parse_output("\n".join(out_parts))

    if key == "peewee":
        cwd = upstream_bench_dir / "peewee"
        mods = ["set_up", *(f"test_{c}" for c in "abcdefghijk")]
        r = subprocess.run(
            [sys.executable, "-c", _PEEWEE4_SHIM, *mods],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return _parse_output(r.stdout)

    raise KeyError(f"Unknown contender: {key!r}")


def _resolve_upstream(upstream_dir: Path | None, tmpdir: Path) -> tuple[Path, str]:
    if upstream_dir is not None:
        repo_dir = upstream_dir
    else:
        repo_dir = tmpdir / "tortoise-orm-benchmarks"
        subprocess.run(
            ["git", "clone", "--depth", "1", UPSTREAM_REPO_URL, str(repo_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
    commit = subprocess.check_output(
        ["git", "rev-parse", "--short", "HEAD"], cwd=repo_dir, text=True
    ).strip()
    return repo_dir, commit


def _run_suite(
    upstream_dir: Path | None,
    contenders: list[str],
    *,
    iterations: int,
    concurrents: int,
) -> dict[str, Any]:
    password = "benchpassword"
    with (
        tempfile.TemporaryDirectory(prefix="pgdorm_upstream_ormb_") as tmp,
        postgres_container(password=password) as pg,
    ):
        repo_dir, upstream_commit = _resolve_upstream(upstream_dir, Path(tmp))
        bench_dir = repo_dir / "benchmarks"
        pg_port = str(pg.get_exposed_port(5432))
        admin_dsn = f"postgresql://postgres:{password}@127.0.0.1:{pg_port}/{pg.dbname}"
        pg_version = pg_server_version(admin_dsn)

        print(
            f"Running upstream tortoise/orm-benchmarks ({upstream_commit}) + pgdorm "
            f"on PostgreSQL {pg_version}"
        )
        print(f"  iterations={iterations}  concurrents={concurrents}  cpu={cpu_model()}")

        results: dict[str, Any] = {}
        for key in contenders:
            label, driver, is_async = CONTENDER_META[key]
            print(f"\n── Running {label} ──", flush=True)
            tests_out: dict[str, Any] = {}
            all_vals: list[float] = []
            for tk in TEST_ORDER:
                ops = _run_contender_test(
                    key,
                    bench_dir,
                    admin_dsn=admin_dsn,
                    password=password,
                    pg_port=pg_port,
                    test_num=TEST_NUM[tk],
                    iterations=iterations,
                    concurrents=concurrents,
                )
                missing = [op for op in OP_ORDER if op not in ops]
                if missing:
                    raise RuntimeError(f"{key} {tk} missing ops: {missing}")
                vals = [ops[op] for op in OP_ORDER]
                all_vals.extend(vals)
                tests_out[tk] = {
                    "ops": ops,
                    "geomean_rows_per_sec": round(_geomean(vals), 1),
                }

            # Per-family geometric means across all 3 models (Test 1 + Test 2 + Test 3)
            families = {
                "writes": ("A", "B", "C"),
                "reads": ("D", "E", "F"),
                "projections": ("G", "H"),
                "mutations": ("I", "J", "K"),
            }
            family_gm = {
                fname: round(
                    _geomean([tests_out[tk]["ops"][op] for tk in TEST_ORDER for op in fops]), 1
                )
                for fname, fops in families.items()
            }
            overall = round(_geomean(all_vals), 1)
            results[key] = {
                "name": key,
                "label": label,
                "driver": driver,
                "is_async": is_async,
                "source": "pgdorm" if key == "pgdorm" else "upstream",
                "version": _lib_version(key),
                "overall_geomean_rows_per_sec": overall,
                "family_geomean_rows_per_sec": family_gm,
                "tests": tests_out,
            }
            print(
                f"  {label:24s} {results[key]['version']:8s} | overall={overall:9.1f} rows/s "
                f"(T1={tests_out['test_1']['geomean_rows_per_sec']:.1f}, "
                f"T2={tests_out['test_2']['geomean_rows_per_sec']:.1f}, "
                f"T3={tests_out['test_3']['geomean_rows_per_sec']:.1f})",
                flush=True,
            )

    return {
        "schema_version": 2,
        "metric": "rows_per_sec",
        "higher_is_better": True,
        "upstream_repo": "https://github.com/tortoise/orm-benchmarks",
        "upstream_commit": upstream_commit,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": {
            "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine(),
            "cpu": cpu_model(),
            "cpu_cores": os.cpu_count(),
            "ram_gb": ram_gb(),
            "python": platform.python_version(),
            "postgresql": pg_version,
            "vcs_revision": vcs_revision(),
        },
        "config": {
            "iterations": iterations,
            "concurrents": concurrents,
        },
        "test_order": list(TEST_ORDER),
        "op_order": list(OP_ORDER),
        "contender_order": contenders,
        "contenders": results,
    }


_APP = App(
    name="python -m bench.orm_benchmarks.run",
    help="Run upstream tortoise/orm-benchmarks verbatim alongside pgdorm on PG 18+.",
)


@_APP.default
def _run_cli(
    *,
    upstream_dir: Annotated[
        Path | None,
        Parameter(
            help="Optional local clone of tortoise/orm-benchmarks (clones fresh if omitted)."
        ),
    ] = None,
    contenders: Annotated[str | None, Parameter(help="Comma-separated contender subset.")] = None,
    iterations: Annotated[int, Parameter(help="Benchmark iteration count.")] = 1000,
    concurrents: Annotated[int, Parameter(help="Concurrency level.")] = 10,
    output: Annotated[Path, Parameter(help="Output JSON path.")] = DEFAULT_OUTPUT,
) -> None:
    contender_list = (
        [c.strip() for c in contenders.split(",") if c.strip()]
        if contenders
        else list(CONTENDER_ORDER)
    )
    payload = _run_suite(
        upstream_dir,
        contender_list,
        iterations=iterations,
        concurrents=concurrents,
    )
    output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {output}")


def main(argv: Sequence[str] | None = None) -> None:
    _APP(list(argv) if argv is not None else None, result_action="return_value")


if __name__ == "__main__":
    main()
