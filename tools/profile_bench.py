"""Zero-flag Python 3.15 Tachyon benchmark profiler for `pgdorm`.

Profiles the 18 canonical `pgdorm` benchmark workloads (`bench/worker.py`) at 5 kHz CPU
sampling (`--mode cpu --native --collapsed`) against a disposable PostgreSQL 19 instance,
parses the `.collapsed` stacks directly in Python, and prints per-scenario and global
`pgdorm` hotspot summaries to stdout.

On Linux, Tachyon runs natively against a disposable PostgreSQL 19 instance.
On macOS, Tachyon runs inside a disposable `ghcr.io/astral-sh/uv:python3.15-trixie-slim`
container with `CAP_SYS_PTRACE` (zero `sudo`, cached Linux venv volume) so both developers
and agents can profile autonomously.

Usage:
    uv run --no-sync python tools/profile_bench.py
    uv run --no-sync python tools/profile_bench.py bulk_insert bulk_update copy_ingest
    uv run --no-sync python tools/profile_bench.py --compare /tmp/pgdorm-baseline/tachyon
"""

import contextlib
import importlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Protocol

import typer

from cli_runner import run_typer_app

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PROFILE_RATE = "5khz"
PROFILE_MODE = "cpu"
PROFILE_SCALE = "full"
PROFILE_IMAGE = "ghcr.io/astral-sh/uv:python3.15-trixie-slim"
PG_IMAGE = "postgres:19-alpine"
VENV_VOLUME = "pgdorm-tachyon-venv"
UV_CACHE_VOLUME = "pgdorm-tachyon-uv-cache"
DEFAULT_OUT_DIR = Path(tempfile.gettempdir()) / "pgdorm-tachyon-bench"
_CONTAINER_DSN_ENV = "PGDORM_PROFILE_DSN"
_CONTAINER_OUT_ENV = "PGDORM_PROFILE_OUT_DIR"

# Canonical 18 pgdorm benchmark scenarios and tuned repeat counts for dense 5 kHz sampling.
SCENARIO_REPEATS: dict[str, int] = {
    "pipeline_tx": 120,
    "bulk_insert": 12,
    "bulk_update": 12,
    "bulk_read_oltp": 15,
    "keyset_pagination": 100,
    "staging_merge": 12,
    "rls_tenant_query": 100,
    "nested_json_api": 120,
    "rich_types_codec": 25,
    "deep_join_graph": 60,
    "point_lookup": 120,
    "workflow_checkin": 120,
    "workflow_escalation": 120,
    "copy_ingest": 10,
    "get_or_create_batch": 15,
    "work_queue_claim": 80,
    "nested_m2m_api": 120,
    "distinct_on_latest": 25,
    "stream_export": 5,
    "nested_top_n": 40,
    "contended_booking": 1,
    "dashboard_queries": 1,
}

_NON_TIMED_FN_PREFIXES: tuple[str, ...] = (
    "verify",
    "before_each",
    "reset",
    "clear_",
    "setup_",
    "read_",
    "probe_",
)
_FALLBACK_PSYCOPG_FILES: frozenset[str] = frozenset(
    {
        "cursor_async.py",
        "connection_async.py",
        "_cursor_base.py",
        "_queries.py",
        "waiting.py",
        "copy_async.py",
        "_copy_base.py",
        "adapt.py",
        "_pipeline.py",
        "_pipeline_async.py",
    }
)
_FALLBACK_PYDANTIC_FILES: frozenset[str] = frozenset(
    {"type_adapter.py", "main.py", "_internal.py", "fields.py"}
)
_GENERIC_COLLIDING_FILES: frozenset[str] = frozenset(
    {
        "__init__.py",
        "__main__.py",
        "abc.py",
        "array.py",
        "copy.py",
        "datetime.py",
        "json.py",
        "string.py",
        "types.py",
        "typing.py",
    }
)
_HARNESS_FILES: frozenset[str] = frozenset({"metrics.py", "server_counters.py"})


@lru_cache(maxsize=1)
def _pgdorm_basenames() -> frozenset[str]:
    root = REPO_ROOT / "python" / "pgdorm"
    excluded = (
        _GENERIC_COLLIDING_FILES
        | _pkg_basenames("psycopg", _FALLBACK_PSYCOPG_FILES)
        | _pkg_basenames("pydantic", _FALLBACK_PYDANTIC_FILES)
    )
    return frozenset(p.name for p in root.rglob("*.py") if p.name not in excluded)


@lru_cache(maxsize=4)
def _pkg_basenames(pkg_name: str, fallback: frozenset[str]) -> frozenset[str]:
    try:
        mod = importlib.import_module(pkg_name)
        mod_file = getattr(mod, "__file__", None)
        if isinstance(mod_file, str):
            pkg_dir = Path(mod_file).resolve().parent
            found = {
                p.name for p in pkg_dir.rglob("*.py") if p.name not in _GENERIC_COLLIDING_FILES
            }
            return frozenset(found) | fallback
    except ImportError:
        pass
    return fallback


@dataclass(frozen=True, kw_only=True, slots=True)
class ScenarioProfile:
    """Parsed 5 kHz Tachyon profile summary for one benchmark scenario."""

    scenario: str
    repeats: int
    total_samples: int
    timed_samples: int
    median_ms: float | None
    buckets: Mapping[str, int]
    pgdorm_leaves: Mapping[str, int]
    pgdorm_inclusive: Mapping[str, int]


class _DockerContainerProto(Protocol):
    @property
    def attrs(self) -> Mapping[str, object]: ...

    def reload(self) -> None: ...
    def wait(self) -> Mapping[str, object]: ...
    def logs(self, *, stream: bool = False, follow: bool = False) -> Iterable[bytes]: ...
    def remove(self, *, force: bool = False) -> None: ...


class _DockerContainersProto(Protocol):
    def run(
        self,
        image: str,
        command: Sequence[str] | str | None = None,
        **kwargs: object,
    ) -> _DockerContainerProto: ...


class _DockerClientProto(Protocol):
    containers: _DockerContainersProto

    def close(self) -> None: ...


class _DockerModProto(Protocol):
    def from_env(self) -> _DockerClientProto: ...


def resolve_scenarios(requested: Sequence[str] | None) -> tuple[str, ...]:
    """Validate optional positional scenario names against `SCENARIO_REPEATS`."""
    if not requested:
        return tuple(SCENARIO_REPEATS)
    unknown = [s for s in requested if s not in SCENARIO_REPEATS]
    if unknown:
        valid = ", ".join(SCENARIO_REPEATS)
        raise ValueError(f"Unknown scenario(s): {', '.join(unknown)}. Valid: {valid}")
    seen: set[str] = set()
    ordered: list[str] = []
    for name in requested:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return tuple(ordered)


def normalize_frame(frame: str) -> str:
    """Shorten absolute paths in a collapsed stack frame to repo-relative or package form."""
    if "python/pgdorm/" in frame:
        return frame.split("python/", 1)[1]
    if "bench/" in frame:
        return "bench/" + frame.split("bench/", 1)[1]
    if "site-packages/" in frame:
        return frame.split("site-packages/", 1)[1]
    return frame


def _frame_file_and_func(frame: str) -> tuple[str, str]:
    parts = frame.split(":")
    file_part = Path(parts[0]).name if parts else frame
    func_part = parts[1] if len(parts) >= 2 else ""
    return file_part, func_part


def _classify_bare_filename(fname: str) -> str:
    if fname in _pgdorm_basenames():
        return "pgdorm"
    if fname in _pkg_basenames("psycopg", _FALLBACK_PSYCOPG_FILES):
        return "psycopg"
    if fname in _pkg_basenames("pydantic", _FALLBACK_PYDANTIC_FILES):
        return "pydantic"
    return "stdlib"


def classify_frame(frame: str) -> str:
    """Classify a frame into `pgdorm`, `psycopg`, `pydantic`, `native`, or `stdlib`."""
    if frame.startswith("<"):
        return "native"
    file_spec = frame.split(":", 1)[0]
    if file_spec.startswith("pgdorm/") or "python/pgdorm/" in file_spec:
        return "pgdorm"
    if "psycopg" in file_spec:
        return "psycopg"
    if "pydantic" in file_spec:
        return "pydantic"
    return "stdlib" if "/" in file_spec else _classify_bare_filename(file_spec)


def _is_timed_stack(stack: str) -> bool:
    if "metrics.py:_run_one_sample:" not in stack:
        return False
    frames = stack.split(";")
    for idx, frame in enumerate(frames):
        if "metrics.py:_run_one_sample:" not in frame:
            continue
        if idx + 1 >= len(frames):
            return False
        nxt = frames[idx + 1]
        fname, func = _frame_file_and_func(nxt)
        if nxt.startswith("<") or fname in _HARNESS_FILES:
            return False
        short_fn = func.rsplit(".", 1)[-1]
        return not short_fn.startswith(_NON_TIMED_FN_PREFIXES)
    return False


def _read_median_ms(worker_json: Path, scenario: str) -> float | None:
    if not worker_json.is_file():
        return None
    try:
        payload = json.loads(worker_json.read_text(encoding="utf-8"))
        work = payload["scenarios"][scenario]["work"]
        val = work.get("cpu_ms_median")
        if val is None:
            val = work.get("wall_ms_median")
        return float(val) if val is not None else None
    except OSError, KeyError, TypeError, ValueError:
        return None


def _read_collapsed_entries(raw: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    all_entries: list[tuple[str, int]] = []
    timed_entries: list[tuple[str, int]] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or " " not in stripped:
            continue
        stack, count_str = stripped.rsplit(" ", 1)
        try:
            count = int(count_str)
        except ValueError:
            continue
        if count <= 0:
            continue
        all_entries.append((stack, count))
        if _is_timed_stack(stack):
            timed_entries.append((stack, count))
    return all_entries, timed_entries


def _tally_stacks(
    entries: Sequence[tuple[str, int]],
) -> tuple[Counter[str], Counter[str], Counter[str]]:
    buckets: Counter[str] = Counter()
    pgdorm_leaves: Counter[str] = Counter()
    pgdorm_inclusive: Counter[str] = Counter()
    for stack, count in entries:
        frames = [normalize_frame(f) for f in stack.split(";") if f and not f.startswith("tid:")]
        if not frames:
            continue
        leaf = frames[-1]
        bucket = classify_frame(leaf)
        buckets[bucket] += count
        if bucket == "pgdorm":
            pgdorm_leaves[leaf] += count
        for fr in {f for f in frames if classify_frame(f) == "pgdorm"}:
            pgdorm_inclusive[fr] += count
    return buckets, pgdorm_leaves, pgdorm_inclusive


def parse_collapsed_file(
    scenario: str,
    collapsed_path: Path,
    *,
    worker_json: Path | None = None,
    repeats: int | None = None,
) -> ScenarioProfile:
    """Parse a Tachyon `.collapsed` file into hot-path bucket shares and `pgdorm` hotspots."""
    raw = collapsed_path.read_text(encoding="utf-8", errors="replace").replace("\x00", "")
    all_entries, timed_entries = _read_collapsed_entries(raw)
    total_samples = sum(c for _, c in all_entries)
    active = timed_entries or all_entries
    timed_samples = sum(c for _, c in active)
    buckets, pgdorm_leaves, pgdorm_inclusive = _tally_stacks(active)
    median_ms = _read_median_ms(worker_json, scenario) if worker_json is not None else None
    return ScenarioProfile(
        scenario=scenario,
        repeats=repeats if repeats is not None else SCENARIO_REPEATS.get(scenario, 12),
        total_samples=total_samples,
        timed_samples=timed_samples,
        median_ms=median_ms,
        buckets=dict(buckets),
        pgdorm_leaves=dict(pgdorm_leaves),
        pgdorm_inclusive=dict(pgdorm_inclusive),
    )


def _pct(part: int, whole: int) -> str:
    return f"{(100.0 * part / whole):5.1f}%" if whole > 0 else "  0.0%"


def _format_top_leaf(profile: ScenarioProfile) -> str:
    if not profile.pgdorm_leaves or profile.timed_samples == 0:
        return "-"
    frame, cnt = max(profile.pgdorm_leaves.items(), key=lambda kv: kv[1])
    pct = 100.0 * cnt / profile.timed_samples
    return f"{pct:.1f}% {frame}"


def _aggregate_hotspots(
    profiles: Sequence[ScenarioProfile],
    *,
    inclusive: bool,
) -> tuple[Counter[str], dict[str, Counter[str]]]:
    totals: Counter[str] = Counter()
    by_scenario: dict[str, Counter[str]] = {}
    for prof in profiles:
        src = prof.pgdorm_inclusive if inclusive else prof.pgdorm_leaves
        for frame, cnt in src.items():
            totals[frame] += cnt
            by_scenario.setdefault(frame, Counter())[prof.scenario] += cnt
    return totals, by_scenario


def _format_hotspot_section(
    title: str,
    totals: Counter[str],
    by_scenario: dict[str, Counter[str]],
    total_timed: int,
    *,
    limit: int = 15,
) -> list[str]:
    lines = ["", title, "-" * len(title)]
    if not totals:
        lines.append("  (no pgdorm frames sampled)")
        return lines
    for frame, cnt in totals.most_common(limit):
        top_sc = ", ".join(f"{sc}:{n}" for sc, n in by_scenario[frame].most_common(3))
        lines.append(f"  {_pct(cnt, total_timed)} ({cnt:5d})  {frame}  [{top_sc}]")
    return lines


def format_report(profiles: Sequence[ScenarioProfile], *, out_dir: Path) -> str:
    """Format per-scenario breakdown and global `pgdorm` leaf/inclusive hotspot tables."""
    total_timed = sum(p.timed_samples for p in profiles)
    total_all = sum(p.total_samples for p in profiles)
    lines = [
        f"Tachyon {PROFILE_RATE} CPU Profile Summary ({len(profiles)} scenarios, "
        f"{total_timed} timed / {total_all} total samples)",
        "",
        f"{'Scenario':<22} {'Rep':>3} {'CPU ms':>7} {'Timed':>6} "
        f"{'pgdorm':>7} {'psyco':>7} {'native':>7}  Top pgdorm leaf",
        "-" * 108,
    ]
    for prof in profiles:
        ms_str = f"{prof.median_ms:7.2f}" if prof.median_ms is not None else "      -"
        lines.append(
            f"{prof.scenario:<22} {prof.repeats:>3} {ms_str} {prof.timed_samples:>6} "
            f"{_pct(prof.buckets.get('pgdorm', 0), prof.timed_samples):>7} "
            f"{_pct(prof.buckets.get('psycopg', 0), prof.timed_samples):>7} "
            f"{_pct(prof.buckets.get('native', 0), prof.timed_samples):>7}  "
            f"{_format_top_leaf(prof)}"
        )

    leaf_totals, leaf_sc = _aggregate_hotspots(profiles, inclusive=False)
    incl_totals, incl_sc = _aggregate_hotspots(profiles, inclusive=True)
    lines.extend(
        _format_hotspot_section(
            "Global Top 15 pgdorm Leaf Hotspots", leaf_totals, leaf_sc, total_timed
        )
    )
    lines.extend(
        _format_hotspot_section(
            "Global Top 15 pgdorm Inclusive Hotspots", incl_totals, incl_sc, total_timed
        )
    )
    lines.append("")
    lines.append(f"Raw .collapsed profiles saved in: {out_dir}")
    return "\n".join(lines)


def build_worker_tachyon_cmd(
    scenario: str,
    *,
    dsn: str,
    collapsed_path: Path,
    worker_json: Path,
    repeats: int,
    python: str = sys.executable,
) -> list[str]:
    """Build the `python -m profiling.sampling run ... -m bench.worker ...` command."""
    return [
        python,
        "-m",
        "profiling.sampling",
        "run",
        "-r",
        PROFILE_RATE,
        "--mode",
        PROFILE_MODE,
        "--native",
        "--collapsed",
        "-o",
        str(collapsed_path),
        "-m",
        "bench.worker",
        "--adapter",
        "pgdorm",
        "--dsn",
        dsn,
        "--scale",
        PROFILE_SCALE,
        "--repeats",
        str(repeats),
        "--scenarios",
        scenario,
        "--out",
        str(worker_json),
    ]


def run_local_sweep(dsn: str, scenarios: Sequence[str], out_dir: Path) -> None:
    """Profile each scenario sequentially with Tachyon on the current Linux host/container."""
    out_dir.mkdir(parents=True, exist_ok=True)
    total = len(scenarios)
    for idx, scenario in enumerate(scenarios, start=1):
        repeats = SCENARIO_REPEATS[scenario]
        collapsed = out_dir / f"{scenario}.collapsed"
        worker_json = out_dir / f"{scenario}.worker.json"
        cmd = build_worker_tachyon_cmd(
            scenario,
            dsn=dsn,
            collapsed_path=collapsed,
            worker_json=worker_json,
            repeats=repeats,
        )
        t0 = time.perf_counter()
        typer.echo(
            f"[{idx:02d}/{total:02d}] Profiling {scenario} "
            f"(repeats={repeats}, rate={PROFILE_RATE}) ..."
        )
        res = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, check=False)
        elapsed = time.perf_counter() - t0
        if res.returncode != 0:
            raise RuntimeError(
                f"Tachyon profiling failed for {scenario} (exit {res.returncode}):\n"
                f"{res.stdout}\n{res.stderr}"
            )
        typer.echo(f"  OK in {elapsed:.1f}s")


def _extract_pg_endpoints(container: _DockerContainerProto) -> tuple[str, str]:
    net = container.attrs.get("NetworkSettings")
    assert isinstance(net, Mapping)
    ip_addr = net.get("IPAddress")
    if not isinstance(ip_addr, str) or not ip_addr:
        networks = net.get("Networks")
        assert isinstance(networks, Mapping)
        for cfg in networks.values():
            if (
                isinstance(cfg, Mapping)
                and isinstance(cfg.get("IPAddress"), str)
                and cfg["IPAddress"]
            ):
                ip_addr = cfg["IPAddress"]
                break
    assert isinstance(ip_addr, str)
    assert ip_addr, "Failed to resolve PG container bridge IP"
    ports = net.get("Ports")
    assert isinstance(ports, Mapping)
    bindings = ports.get("5432/tcp")
    assert isinstance(bindings, list)
    assert bindings
    assert isinstance(bindings[0], Mapping)
    host_port = str(bindings[0]["HostPort"])
    return (
        f"postgresql://postgres:postgres@127.0.0.1:{host_port}/postgres",
        f"postgresql://postgres:postgres@{ip_addr}:5432/postgres",
    )


def _wait_pg_and_seed_rls(host_dsn: str, *, timeout_s: float = 30.0) -> None:
    import psycopg  # noqa: PLC0415

    from bench.run import _ensure_rls_role  # noqa: PLC0415

    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(host_dsn, connect_timeout=2, autocommit=True) as conn:
                conn.execute("SELECT 1")
        except Exception as exc:  # noqa: BLE001 — retry until PG accepts TCP connections
            last_err = exc
            time.sleep(0.2)
        else:
            _ensure_rls_role(host_dsn)
            return
    raise RuntimeError(f"PostgreSQL container failed to become ready: {last_err}")


def _run_docker_sweep(scenarios: Sequence[str], out_dir: Path) -> None:
    docker_mod: _DockerModProto = importlib.import_module("docker")
    client = docker_mod.from_env()
    out_dir.mkdir(parents=True, exist_ok=True)
    pg_ct: _DockerContainerProto | None = None
    prof_ct: _DockerContainerProto | None = None
    try:
        typer.echo(f"[profile-bench] Starting disposable {PG_IMAGE} ...")
        pg_ct = client.containers.run(
            PG_IMAGE,
            command="postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off",
            detach=True,
            ports={"5432/tcp": ("127.0.0.1", None)},
            environment={"POSTGRES_PASSWORD": "postgres"},
        )
        pg_ct.reload()
        host_dsn, container_dsn = _extract_pg_endpoints(pg_ct)
        _wait_pg_and_seed_rls(host_dsn)

        quoted_scenarios = " ".join(shlex.quote(s) for s in scenarios)
        inner_cmd = (
            "set -e; "
            "uv sync --locked --no-install-project --no-dev --extra binary --quiet; "
            f"/opt/pgdorm-venv/bin/python /workspace/tools/profile_bench.py {quoted_scenarios}"
        )
        typer.echo(
            f"[profile-bench] Launching Tachyon container ({PROFILE_IMAGE}, CAP_SYS_PTRACE) ..."
        )
        prof_ct = client.containers.run(
            PROFILE_IMAGE,
            command=["sh", "-c", inner_cmd],
            detach=True,
            cap_add=["SYS_PTRACE"],
            working_dir="/workspace",
            environment={
                "UV_PROJECT_ENVIRONMENT": "/opt/pgdorm-venv",
                "UV_CACHE_DIR": "/root/.cache/uv",
                "PYTHONPATH": "/workspace/python:/workspace",
                "PYTHONDONTWRITEBYTECODE": "1",
                _CONTAINER_DSN_ENV: container_dsn,
                _CONTAINER_OUT_ENV: "/profiles",
            },
            volumes={
                str(REPO_ROOT): {"bind": "/workspace", "mode": "ro"},
                str(out_dir.resolve()): {"bind": "/profiles", "mode": "rw"},
                VENV_VOLUME: {"bind": "/opt/pgdorm-venv", "mode": "rw"},
                UV_CACHE_VOLUME: {"bind": "/root/.cache/uv", "mode": "rw"},
            },
        )
        for chunk in prof_ct.logs(stream=True, follow=True):
            sys.stdout.write(chunk.decode("utf-8", errors="replace"))
            sys.stdout.flush()
        wait_res = prof_ct.wait()
        status_code = int(str(wait_res.get("StatusCode", 1)))
        if status_code != 0:
            raise RuntimeError(f"Profiler container exited with code {status_code}")
    finally:
        if prof_ct is not None:
            with contextlib.suppress(Exception):
                prof_ct.remove(force=True)
        if pg_ct is not None:
            with contextlib.suppress(Exception):
                pg_ct.remove(force=True)
        with contextlib.suppress(Exception):
            client.close()


def _run_native_linux_sweep(scenarios: Sequence[str], out_dir: Path) -> None:
    from bench.run import _ensure_rls_role  # noqa: PLC0415
    from pgdorm.testing import (  # noqa: PLC0415
        NativePgCluster,
        find_native_pg_binaries,
        postgres_container,
    )

    if find_native_pg_binaries(19) is not None:
        with NativePgCluster(major=19) as cluster:
            dsn = cluster.dsn
            _ensure_rls_role(dsn)
            run_local_sweep(dsn, scenarios, out_dir)
        return
    with postgres_container() as pg_box:
        dsn = pg_box.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
        _ensure_rls_role(dsn)
        run_local_sweep(dsn, scenarios, out_dir)


def load_profiles_from_dir(
    scenarios: Sequence[str],
    profile_dir: Path,
    *,
    require_all: bool = True,
) -> list[ScenarioProfile]:
    """Load parsed `ScenarioProfile` records for `scenarios` from `profile_dir`."""
    loaded: list[ScenarioProfile] = []
    for sc in scenarios:
        collapsed = profile_dir / f"{sc}.collapsed"
        if not collapsed.is_file():
            if require_all:
                raise FileNotFoundError(f"Missing collapsed profile: {collapsed}")
            continue
        loaded.append(
            parse_collapsed_file(
                sc,
                collapsed,
                worker_json=profile_dir / f"{sc}.worker.json",
                repeats=SCENARIO_REPEATS[sc],
            )
        )
    return loaded


def _fmt_float_delta(base: float | None, curr: float | None) -> tuple[str, str, str]:
    b_str = f"{base:7.2f}" if base is not None else "      -"
    c_str = f"{curr:7.2f}" if curr is not None else "      -"
    if base is None or curr is None:
        return b_str, c_str, "              -"
    diff = curr - base
    pct = f" ({(100.0 * diff / base):+5.1f}%)" if base > 0 else ""
    return b_str, c_str, f"{diff:+7.2f}{pct}"


def _fmt_int_delta(base: int | None, curr: int) -> tuple[str, str]:
    if base is None:
        return "     -", "             -"
    diff = curr - base
    pct = f" ({(100.0 * diff / base):+5.1f}%)" if base > 0 else ""
    return f"{base:6d}", f"{diff:+6d}{pct}"


def format_comparison(
    baseline: Sequence[ScenarioProfile],
    current: Sequence[ScenarioProfile],
    *,
    baseline_dir: Path,
) -> str:
    """Format per-scenario CPU/timed-sample deltas and newly appearing Top-15 pgdorm leaves."""
    base_by_sc = {p.scenario: p for p in baseline}
    lines = [
        f"Comparison vs Baseline ({baseline_dir})",
        "",
        f"{'Scenario':<22} {'Base ms':>7} {'New ms':>7} {'Delta ms':>15} "
        f"{'Base':>6} {'New':>6} {'Delta timed':>14}",
        "-" * 85,
    ]
    for prof in current:
        prev = base_by_sc.get(prof.scenario)
        b_ms, c_ms, d_ms = _fmt_float_delta(prev.median_ms if prev else None, prof.median_ms)
        b_cnt, d_cnt = _fmt_int_delta(prev.timed_samples if prev else None, prof.timed_samples)
        lines.append(
            f"{prof.scenario:<22} {b_ms} {c_ms} {d_ms:>15} "
            f"{b_cnt} {prof.timed_samples:>6} {d_cnt:>14}"
        )

    base_leaves, _ = _aggregate_hotspots(baseline, inclusive=False)
    curr_leaves, curr_sc = _aggregate_hotspots(current, inclusive=False)
    base_top15 = {frame for frame, _ in base_leaves.most_common(15)}
    total_timed = sum(p.timed_samples for p in current)
    new_top15 = [(f, c) for f, c in curr_leaves.most_common(15) if f not in base_top15]

    title = "Newly Appearing Top 15 pgdorm Leaf Hotspots"
    lines.extend(["", title, "-" * len(title)])
    if not new_top15:
        lines.append("  (none)")
        return "\n".join(lines)
    for frame, cnt in new_top15:
        prev_cnt = base_leaves.get(frame, 0)
        top_sc = ", ".join(f"{sc}:{n}" for sc, n in curr_sc[frame].most_common(3))
        lines.append(
            f"  NEW {_pct(cnt, total_timed)} ({cnt:5d}, was {prev_cnt:5d})  {frame}  [{top_sc}]"
        )
    return "\n".join(lines)


def run_profile_bench(
    scenarios: Sequence[str] | None = None,
    *,
    compare: Path | None = None,
) -> int:
    """Run 5 kHz Tachyon profiling across `scenarios` (all 18 by default) and print summary."""
    selected = resolve_scenarios(scenarios)
    if compare is not None and not compare.is_dir():
        raise ValueError(f"Baseline profile directory not found: {compare}")
    env_dsn = os.environ.get(_CONTAINER_DSN_ENV)
    out_dir = Path(os.environ.get(_CONTAINER_OUT_ENV, str(DEFAULT_OUT_DIR)))
    if env_dsn:
        run_local_sweep(env_dsn, selected, out_dir)
        return 0

    if sys.platform == "darwin":
        _run_docker_sweep(selected, out_dir)
    else:
        _run_native_linux_sweep(selected, out_dir)

    profiles = load_profiles_from_dir(selected, out_dir, require_all=True)
    typer.echo("")
    typer.echo(format_report(profiles, out_dir=out_dir))
    if compare is not None:
        baseline = load_profiles_from_dir(selected, compare, require_all=False)
        typer.echo("")
        typer.echo(format_comparison(baseline, profiles, baseline_dir=compare))
    return 0


_APP = typer.Typer(
    name="python tools/profile_bench.py",
    help=(
        "Profile the 18 pgdorm benchmarks at 5 kHz with Python 3.15 Tachyon "
        "and print pgdorm hotspot summaries."
    ),
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _cli(
    scenarios: Annotated[
        list[str] | None,
        typer.Argument(
            help="Optional scenario names to profile (defaults to all 18 pgdorm benchmarks)."
        ),
    ] = None,
    compare: Annotated[
        Path | None,
        typer.Option("--compare", help="Baseline profile dir to diff ms/samples/hotspots against."),
    ] = None,
) -> None:
    try:
        rc = run_profile_bench(scenarios, compare=compare)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(2) from exc
    if rc != 0:
        raise typer.Exit(rc)


def main(argv: Sequence[str] | None = None) -> int:
    return run_typer_app(_APP, argv)


if __name__ == "__main__":
    raise SystemExit(main())
