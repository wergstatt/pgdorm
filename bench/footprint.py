"""Measure compressed wheel & unpacked install footprint for all 8 benchmarked ORMs.

Reads pinned versions, markers, extras, and compressed wheel byte sizes from `uv.lock`,
measures unpacked on-disk bytes from the active `.venv` (excluding `__pycache__`/`.pyc`),
and builds a stripped release wheel for `pgdorm` via `maturin build --release --strip`.
"""

import importlib.metadata as importlib_metadata
import json
import os
import platform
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

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCK_PATH = REPO_ROOT / "uv.lock"
DEFAULT_OUT = REPO_ROOT / "bench" / "footprint_results.json"

DRIVER_PACKAGES = frozenset({"asyncpg", "psycopg", "psycopg-binary", "psycopg-c"})


@dataclass(frozen=True, kw_only=True, slots=True)
class ContenderSpec:
    key: str
    label: str
    orm_pkg: str
    driver_label: str
    roots: tuple[tuple[str, tuple[str, ...]], ...]
    # Opt-in integrations: measured, shown separately, never counted in the required install.
    extras: tuple[tuple[str, tuple[str, ...]], ...] = ()


CONTENDERS: tuple[ContenderSpec, ...] = (
    ContenderSpec(
        key="pgdorm",
        label="pgdorm",
        orm_pkg="pgdorm",
        driver_label="built-in Rust wire",
        roots=(("pgdorm", ()),),
        extras=(("pgdorm", ("pydantic",)),),
    ),
    ContenderSpec(
        key="sqlalchemy",
        label="SQLAlchemy 2",
        orm_pkg="sqlalchemy",
        driver_label="asyncpg",
        roots=(("sqlalchemy", ("asyncio",)), ("asyncpg", ())),
    ),
    ContenderSpec(
        key="sqlmodel",
        label="SQLModel",
        orm_pkg="sqlmodel",
        driver_label="asyncpg",
        roots=(("sqlmodel", ()), ("sqlalchemy", ("asyncio",)), ("asyncpg", ())),
    ),
    ContenderSpec(
        key="sqldataclass",
        label="SQLDataclass",
        orm_pkg="sqldataclass",
        driver_label="psycopg[binary]",
        roots=(("sqldataclass", ()), ("psycopg", ("binary",))),
    ),
    ContenderSpec(
        key="django",
        label="Django ORM",
        orm_pkg="django",
        driver_label="psycopg[binary]",
        roots=(("django", ()), ("psycopg", ("binary",))),
    ),
    ContenderSpec(
        key="tortoise",
        label="Tortoise ORM",
        orm_pkg="tortoise-orm",
        driver_label="asyncpg",
        roots=(("tortoise-orm", ()), ("asyncpg", ())),
    ),
    ContenderSpec(
        key="piccolo",
        label="Piccolo ORM",
        orm_pkg="piccolo",
        driver_label="asyncpg",
        roots=(("piccolo", ()), ("asyncpg", ())),
    ),
    ContenderSpec(
        key="peewee",
        label="Peewee",
        orm_pkg="peewee",
        driver_label="psycopg[binary]",
        roots=(("peewee", ()), ("psycopg", ("binary",))),
    ),
)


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
    extras_label: str
    extras_wheel_bytes: int
    extras_unpacked_bytes: int
    packages: tuple[PackageSize, ...]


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
        url = str(wheel["url"])
        filename = url.rsplit("/", 1)[-1]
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
    env = dict(os.environ)
    rustup_bin = "/opt/homebrew/opt/rustup/bin"
    if Path(rustup_bin).is_dir() and rustup_bin not in env.get("PATH", ""):
        env["PATH"] = f"{rustup_bin}:{env.get('PATH', '')}"
    maturin_bin = str(Path(sys.executable).parent / "maturin")
    with tempfile.TemporaryDirectory(prefix="pgdorm-footprint-") as tmp:
        subprocess.run(
            [maturin_bin, "build", "--release", "--strip", "--out", tmp],
            cwd=REPO_ROOT,
            env=env,
            check=True,
        )
        wheels = sorted(Path(tmp).glob("pgdorm-*.whl"))
        if not wheels:
            raise RuntimeError("maturin build produced no pgdorm wheel")
        whl = wheels[0]
        with zipfile.ZipFile(whl) as zf:
            unpacked_bytes = sum(info.file_size for info in zf.infolist())
        _, version, _, _ = parse_wheel_filename(whl.name)
        return str(version), whl.name, whl.stat().st_size, unpacked_bytes


def _enqueue_deps(
    queue: deque[tuple[str, tuple[str, ...]]],
    deps: list[dict[str, Any]],
    env: dict[str, str],
) -> None:
    for dep in deps:
        if _marker_matches(dep, env):
            dep_extras = tuple(str(e) for e in dep.get("extra", ()))
            queue.append((canonicalize_name(str(dep["name"])), dep_extras))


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
            continue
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
    full = _resolve_closure(spec.roots + spec.extras, lock, env)
    pkgs: list[PackageSize] = []
    for name in full:
        bucket = _bucket_for(name, spec) if name in required else "extras"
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
    order = {"orm": 0, "driver": 1, "deps": 2, "extras": 3}
    pkgs.sort(key=lambda p: (order[p.bucket], -p.wheel_bytes, p.name))
    w_by = {b: sum(p.wheel_bytes for p in pkgs if p.bucket == b) for b in order}
    u_by = {b: sum(p.unpacked_bytes for p in pkgs if p.bucket == b) for b in order}
    extras_w, extras_u = w_by.pop("extras"), u_by.pop("extras")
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
        extras_label=",".join(e for _, extras in spec.extras for e in extras),
        extras_wheel_bytes=extras_w,
        extras_unpacked_bytes=extras_u,
        packages=tuple(pkgs),
    )


def _vcs_revision() -> str:
    try:
        tmpl = 'change_id.short(12) ++ "/" ++ commit_id.short(12)'
        cmd = ["jj", "--no-pager", "log", "-r", "@", "-T", tmpl, "--no-graph"]
        out = subprocess.check_output(cmd, cwd=REPO_ROOT, text=True, stderr=subprocess.DEVNULL)
        return out.strip() or "unknown"
    except OSError, subprocess.SubprocessError:
        return "unknown"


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
            "vcs_revision": _vcs_revision(),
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
        print(
            f"  {c['label']:14s} ({c['driver']:18s}): "
            f"{w_mib:5.2f} MiB wheel · {u_mib:5.2f} MiB unpacked · {c['package_count']:2d} pkgs"
        )


if __name__ == "__main__":
    main()
