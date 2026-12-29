"""Measure compressed wheel & unpacked install footprint for all benchmarked Python ORMs.

Reads pinned versions, markers, extras, and compressed wheel byte sizes from `uv.lock`,
measures unpacked on-disk bytes from the active `.venv` (excluding `__pycache__`/`.pyc`),
and builds a universal pure-Python wheel for `pgdorm` via `uv build --wheel`.
"""

import importlib.metadata as importlib_metadata
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from collections import deque
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packaging.markers import Marker, default_environment
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename

from bench.footprint_contenders import CONTENDERS, ContenderSpec
from bench.run import vcs_revision

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCK_PATH = REPO_ROOT / "uv.lock"
DEFAULT_OUT = REPO_ROOT / "bench" / "footprint_results.json"

DRIVER_PACKAGES = frozenset({"asyncpg", "oxyde-core", "psycopg", "psycopg-binary", "psycopg-c"})


@dataclass(frozen=True, kw_only=True, slots=True)
class PackageSize:
    name: str
    version: str
    bucket: str
    wheel_filename: str
    wheel_bytes: int
    unpacked_bytes: int


@dataclass(frozen=True, kw_only=True, slots=True)
class OrmFootprint:
    key: str
    label: str
    version: str
    driver: str
    package_count: int
    orm_wheel_bytes: int
    driver_wheel_bytes: int
    deps_wheel_bytes: int
    total_wheel_bytes: int
    orm_unpacked_bytes: int
    driver_unpacked_bytes: int
    deps_unpacked_bytes: int
    total_unpacked_bytes: int
    import_stmt: str
    import_ms_min: float
    import_ms_median: float
    import_instructions_median: int | None
    packages: tuple[PackageSize, ...]


def _measure_cold_import(import_stmt: str, *, runs: int = 5) -> tuple[float, float, int | None]:
    """Measure cold-process import wall ms (min/median) and hardware instructions retired."""
    snippet = (
        "import time\n"
        "from bench.metrics import read_counters\n"
        "c0 = read_counters(); t0 = time.perf_counter_ns()\n"
        f"{import_stmt}\n"
        "t1 = time.perf_counter_ns(); c1 = read_counters()\n"
        "instr = (c1.instructions - c0.instructions) "
        "if (c0.instructions is not None and c1.instructions is not None) else -1\n"
        "print(f'{(t1 - t0) / 1e6:.4f} {instr}')\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{REPO_ROOT / 'python'}{os.pathsep}{REPO_ROOT}"
    wall_ms: list[float] = []
    instrs: list[int] = []
    for _ in range(runs):
        out = subprocess.check_output(
            [sys.executable, "-c", snippet], cwd=REPO_ROOT, env=env, text=True
        ).strip()
        ms_s, in_s = out.splitlines()[-1].split()
        wall_ms.append(float(ms_s))
        val = int(in_s)
        if val >= 0:
            instrs.append(val)
    med_instr = round(statistics.median(instrs)) if instrs else None
    return round(min(wall_ms), 2), round(float(statistics.median(wall_ms)), 2), med_instr


def _load_lock(path: Path = LOCK_PATH) -> dict[str, dict[str, Any]]:
    raw: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
    by_name: dict[str, dict[str, Any]] = {}
    for pkg in raw.get("package", []):
        by_name[canonicalize_name(str(pkg["name"]))] = pkg
    return by_name


def _marker_matches(dep: dict[str, Any], env: dict[str, str]) -> bool:
    marker_str = dep.get("marker")
    if not marker_str:
        return True
    return Marker(str(marker_str)).evaluate(env)


def _select_wheel(pkg: dict[str, Any], tag_rank: dict[str, int]) -> tuple[str, int]:
    best: tuple[int, str, int] | None = None
    for wheel in pkg.get("wheels", []):
        filename = str(wheel["url"]).rsplit("/", 1)[-1]
        _, _, _, tags = parse_wheel_filename(filename)
        ranks = [tag_rank[str(t)] for t in tags if str(t) in tag_rank]
        if not ranks:
            continue
        rank = min(ranks)
        size = int(wheel.get("size", 0))
        if best is None or rank < best[0]:
            best = (rank, filename, size)
    if best is None:
        raise RuntimeError(f"No compatible wheel in uv.lock for {pkg.get('name')!r}")
    return best[1], best[2]


def _installed_unpacked_bytes(dist_name: str) -> int:
    dist = importlib_metadata.distribution(dist_name)
    paths = [
        Path(str(dist.locate_file(rel)))
        for rel in dist.files or ()
        if "__pycache__" not in rel.parts and rel.suffix not in (".pyc", ".pyo")
    ]
    return sum(path.stat().st_size for path in paths if path.is_file())


def _build_pgdorm_release_wheel() -> tuple[str, str, int, int]:
    with tempfile.TemporaryDirectory(prefix="pgdorm-footprint-") as tmp:
        subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", tmp],
            cwd=REPO_ROOT,
            check=True,
        )
        wheels = sorted(Path(tmp).glob("pgdorm-*.whl"))
        if not wheels:
            raise RuntimeError("uv build --wheel produced no pgdorm-*.whl")
        whl = wheels[0]
        wheel_bytes = whl.stat().st_size
        with zipfile.ZipFile(whl) as zf:
            unpacked_bytes = sum(info.file_size for info in zf.infolist())
        _, version, _, _ = parse_wheel_filename(whl.name)
        return str(version), whl.name, wheel_bytes, unpacked_bytes


def _enqueue_deps(
    queue: deque[tuple[str, tuple[str, ...]]],
    deps: list[dict[str, Any]],
    env: dict[str, str],
) -> None:
    for dep in deps:
        if _marker_matches(dep, env):
            sub_extras = tuple(str(e) for e in dep.get("extra", ()))
            queue.append((canonicalize_name(str(dep["name"])), sub_extras))


def _resolve_closure(
    roots: tuple[tuple[str, tuple[str, ...]], ...],
    lock: dict[str, dict[str, Any]],
    env: dict[str, str],
) -> list[str]:
    visited_pkgs: set[str] = set()
    visited_extras: set[tuple[str, str]] = set()
    queue: deque[tuple[str, tuple[str, ...]]] = deque(
        (canonicalize_name(name), extras) for name, extras in roots
    )
    order: list[str] = []
    while queue:
        pkg_name, extras = queue.popleft()
        entry = lock.get(pkg_name)
        if entry is None:
            raise RuntimeError(f"Package {pkg_name!r} missing from uv.lock")
        if pkg_name not in visited_pkgs:
            visited_pkgs.add(pkg_name)
            order.append(pkg_name)
            _enqueue_deps(queue, entry.get("dependencies", []), env)
        opt_map: dict[str, list[dict[str, Any]]] = entry.get("optional-dependencies", {})
        for extra in extras:
            if (pkg_name, extra) not in visited_extras:
                visited_extras.add((pkg_name, extra))
                _enqueue_deps(queue, opt_map.get(extra, []), env)
    return order


def _bucket_for(pkg_name: str, spec: ContenderSpec) -> str:
    if pkg_name == canonicalize_name(spec.orm_pkg):
        return "orm"
    if pkg_name in DRIVER_PACKAGES:
        return "driver"
    return "deps"


def _measure_contender(
    spec: ContenderSpec,
    lock: dict[str, dict[str, Any]],
    env: dict[str, str],
    tag_rank: dict[str, int],
    pgdorm_whl: tuple[str, str, int, int],
) -> OrmFootprint:
    required = _resolve_closure(spec.roots, lock, env)
    pkgs: list[PackageSize] = []
    for name in required:
        bucket = _bucket_for(name, spec)
        if name == "pgdorm":
            ver, fname, w_bytes, u_bytes = pgdorm_whl
        else:
            entry = lock[name]
            ver = str(entry["version"])
            fname, w_bytes = _select_wheel(entry, tag_rank)
            u_bytes = _installed_unpacked_bytes(name)
        pkgs.append(
            PackageSize(
                name=name,
                version=ver,
                bucket=bucket,
                wheel_filename=fname,
                wheel_bytes=w_bytes,
                unpacked_bytes=u_bytes,
            )
        )
    order = {"orm": 0, "driver": 1, "deps": 2}
    pkgs.sort(key=lambda p: (order[p.bucket], -p.wheel_bytes, p.name))
    w_by = {b: sum(p.wheel_bytes for p in pkgs if p.bucket == b) for b in order}
    u_by = {b: sum(p.unpacked_bytes for p in pkgs if p.bucket == b) for b in order}
    imp_min, imp_med, imp_instr = _measure_cold_import(spec.import_stmt)
    return OrmFootprint(
        key=spec.key,
        label=spec.label,
        version=next(p.version for p in pkgs if p.bucket == "orm"),
        driver=spec.driver_label,
        package_count=len(required),
        orm_wheel_bytes=w_by["orm"],
        driver_wheel_bytes=w_by["driver"],
        deps_wheel_bytes=w_by["deps"],
        total_wheel_bytes=sum(w_by.values()),
        orm_unpacked_bytes=u_by["orm"],
        driver_unpacked_bytes=u_by["driver"],
        deps_unpacked_bytes=u_by["deps"],
        total_unpacked_bytes=sum(u_by.values()),
        import_stmt=spec.import_stmt,
        import_ms_min=imp_min,
        import_ms_median=imp_med,
        import_instructions_median=imp_instr,
        packages=tuple(pkgs),
    )


def collect_footprint() -> dict[str, Any]:
    lock = _load_lock()
    raw_env = default_environment()
    env = {k: str(v) for k, v in raw_env.items()}
    tag_rank = {str(tag): i for i, tag in enumerate(sys_tags())}
    pgdorm_whl = _build_pgdorm_release_wheel()
    items = [_measure_contender(spec, lock, env, tag_rank, pgdorm_whl) for spec in CONTENDERS]
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": {
            "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine(),
            "python": platform.python_version(),
            "wheel_tag": str(next(iter(sys_tags()))),
            "vcs_revision": vcs_revision(),
        },
        "contender_order": [item.key for item in items],
        "contenders": {item.key: asdict(item) for item in items},
    }


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    data = collect_footprint()
    out_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({len(data['contenders'])} ORMs):")
    for c in (data["contenders"][key] for key in data["contender_order"]):
        w_mib, u_mib = c["total_wheel_bytes"] / 2**20, c["total_unpacked_bytes"] / 2**20
        imp = c.get("import_ms_median")
        imp_s = f" · import {imp:5.1f} ms" if imp is not None else ""
        print(
            f"  {c['label']:14s} ({c['driver']:18s}): "
            f"{w_mib:5.2f} MiB wheel · {u_mib:5.2f} MiB unpacked · "
            f"{c['package_count']:2d} pkgs{imp_s}"
        )


if __name__ == "__main__":
    main()
