"""Hardware CPU counters (macOS proc_pid_rusage), wall time, and isolated memory measurement."""

import ctypes
import gc
import os
import resource
import statistics
import sys
import time
import tracemalloc
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


class _RusageInfoV6(ctypes.Structure):
    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
        ("ri_child_user_time", ctypes.c_uint64),
        ("ri_child_system_time", ctypes.c_uint64),
        ("ri_child_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_child_interrupt_wkups", ctypes.c_uint64),
        ("ri_child_pageins", ctypes.c_uint64),
        ("ri_child_elapsed_abstime", ctypes.c_uint64),
        ("ri_diskio_bytesread", ctypes.c_uint64),
        ("ri_diskio_byteswritten", ctypes.c_uint64),
        ("ri_cpu_time_qos_default", ctypes.c_uint64),
        ("ri_cpu_time_qos_maintenance", ctypes.c_uint64),
        ("ri_cpu_time_qos_background", ctypes.c_uint64),
        ("ri_cpu_time_qos_utility", ctypes.c_uint64),
        ("ri_cpu_time_qos_legacy", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_initiated", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_interactive", ctypes.c_uint64),
        ("ri_billed_system_time", ctypes.c_uint64),
        ("ri_serviced_system_time", ctypes.c_uint64),
        ("ri_logical_writes", ctypes.c_uint64),
        ("ri_lifetime_max_phys_footprint", ctypes.c_uint64),
        ("ri_instructions", ctypes.c_uint64),
        ("ri_cycles", ctypes.c_uint64),
        ("ri_billed_energy", ctypes.c_uint64),
        ("ri_serviced_energy", ctypes.c_uint64),
        ("ri_interval_max_phys_footprint", ctypes.c_uint64),
        ("ri_runnable_time", ctypes.c_uint64),
        ("ri_flags", ctypes.c_uint64),
        ("ri_user_ptime", ctypes.c_uint64),
        ("ri_system_ptime", ctypes.c_uint64),
        ("ri_pinstructions", ctypes.c_uint64),
        ("ri_pcycles", ctypes.c_uint64),
        ("ri_energy_nj", ctypes.c_uint64),
        ("ri_penergy_nj", ctypes.c_uint64),
        ("ri_secure_time_in_system", ctypes.c_uint64),
        ("ri_secure_ptime_in_system", ctypes.c_uint64),
        ("ri_neural_footprint", ctypes.c_uint64),
        ("ri_lifetime_max_neural_footprint", ctypes.c_uint64),
        ("ri_interval_max_neural_footprint", ctypes.c_uint64),
        ("ri_reserved", ctypes.c_uint64 * 9),
    ]


_LIBPROC: Any = None
if sys.platform == "darwin":
    try:
        _LIBPROC = ctypes.CDLL("/usr/lib/libproc.dylib")
    except OSError:
        _LIBPROC = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ProcessSnapshot:
    instructions: int | None
    cycles: int | None
    cpu_ns: int
    phys_footprint: int


@dataclass(frozen=True, kw_only=True, slots=True)
class WorkStats:
    instructions_median: int | None
    instructions_iqr: int | None
    cycles_median: int | None
    cpu_ms_median: float
    wall_ms_median: float
    wall_ms_iqr: float
    server_ms_median: float | None
    repeats: int
    server_instructions_median: int | None = None
    server_instructions_iqr: int | None = None
    total_instructions_median: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "instructions_median": self.instructions_median,
            "instructions_iqr": self.instructions_iqr,
            "server_instructions_median": self.server_instructions_median,
            "server_instructions_iqr": self.server_instructions_iqr,
            "total_instructions_median": self.total_instructions_median,
            "cycles_median": self.cycles_median,
            "cpu_ms_median": round(self.cpu_ms_median, 3),
            "wall_ms_median": round(self.wall_ms_median, 3),
            "wall_ms_iqr": round(self.wall_ms_iqr, 3),
            "server_ms_median": (
                round(self.server_ms_median, 3) if self.server_ms_median is not None else None
            ),
            "repeats": self.repeats,
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class MemoryStats:
    retained_py_bytes: int
    retained_bytes_per_row: float | None
    peak_py_bytes: int
    phys_delta_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "retained_py_bytes": self.retained_py_bytes,
            "retained_bytes_per_row": (
                round(self.retained_bytes_per_row, 1)
                if self.retained_bytes_per_row is not None
                else None
            ),
            "peak_py_bytes": self.peak_py_bytes,
            "phys_delta_bytes": self.phys_delta_bytes,
        }


def read_counters() -> ProcessSnapshot:
    """Read hardware CPU instructions/cycles and physical footprint for the current process."""
    cpu_ns = time.process_time_ns()
    if _LIBPROC is not None:
        info = _RusageInfoV6()
        ret = _LIBPROC.proc_pid_rusage(os.getpid(), 6, ctypes.byref(info))
        if ret == 0:
            return ProcessSnapshot(
                instructions=int(info.ri_instructions) if info.ri_instructions else None,
                cycles=int(info.ri_cycles) if info.ri_cycles else None,
                cpu_ns=cpu_ns,
                phys_footprint=int(info.ri_phys_footprint),
            )
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux reports KiB, macOS reports bytes.
    phys = rss if sys.platform == "darwin" else rss * 1024
    return ProcessSnapshot(instructions=None, cycles=None, cpu_ns=cpu_ns, phys_footprint=phys)


def read_pid_instructions(pid: int) -> int | None:
    """Read retired hardware CPU instructions for a user-owned process via macOS libproc."""
    if _LIBPROC is None:
        return None
    info = _RusageInfoV6()
    if _LIBPROC.proc_pid_rusage(pid, 6, ctypes.byref(info)) != 0:
        return None
    return int(info.ri_instructions) if info.ri_instructions else None


def has_hw_counters() -> bool:
    return read_counters().instructions is not None


def ensure_release_pgdorm(*, allow_debug: bool = False) -> None:
    """Abort benchmark runs if `_pgdorm` was compiled in debug mode unless explicitly overridden."""
    if allow_debug:
        os.environ["PGDORM_BENCH_ALLOW_DEBUG"] = "1"
        return
    if os.environ.get("PGDORM_BENCH_ALLOW_DEBUG") == "1":
        return
    try:
        from pgdorm import _pgdorm
    except ImportError:
        return

    if _pgdorm.is_debug_build():
        raise RuntimeError(
            "pgdorm._pgdorm is a debug build (debug_assertions=true); benchmark numbers would be "
            "invalid. Rebuild in release mode first:\n"
            '  PATH="/opt/homebrew/opt/rustup/bin:$PATH" '
            "uv run --no-sync maturin develop --release\n"
            "Or pass --allow-debug / set PGDORM_BENCH_ALLOW_DEBUG=1 to override."
        )


def _iqr(values: list[float] | list[int]) -> float:
    if len(values) < 4:
        return float(max(values) - min(values)) if values else 0.0
    qs = statistics.quantiles(values, n=4)
    return float(qs[2] - qs[0])


@dataclass(frozen=True, kw_only=True, slots=True)
class _WorkSample:
    instructions: int | None
    server_instructions: int | None
    cycles: int | None
    cpu_ms: float
    wall_ms: float
    server_ms: float | None


def _delta_int(start: int | None, end: int | None) -> int | None:
    if start is None or end is None:
        return None
    return max(0, end - start)


def _median_int(buf: list[int]) -> int | None:
    return int(statistics.median(buf)) if buf else None


def _iqr_int(buf: list[int]) -> int | None:
    return int(_iqr(buf)) if buf else None


async def _run_warmup[T](
    fn: Callable[[], Awaitable[T]],
    *,
    before_each: Callable[[], Awaitable[None]] | None,
    verify: Callable[[T], None] | None,
    warmup: int,
) -> None:
    for _ in range(warmup):
        if before_each is not None:
            await before_each()
        res = await fn()
        if verify is not None:
            verify(res)


async def _run_one_sample[T](
    fn: Callable[[], Awaitable[T]],
    *,
    before_each: Callable[[], Awaitable[None]] | None,
    verify: Callable[[T], None] | None,
    probe_ms: Callable[[], float | None],
    probe_instr: Callable[[], int | None],
) -> _WorkSample:
    if before_each is not None:
        await before_each()
    gc.collect()
    s0 = probe_ms()
    si0 = probe_instr()
    c0 = read_counters()
    t0 = time.perf_counter_ns()
    res = await fn()
    t1 = time.perf_counter_ns()
    c1 = read_counters()
    si1 = probe_instr()
    s1 = probe_ms()
    if verify is not None:
        verify(res)
    return _WorkSample(
        instructions=_delta_int(c0.instructions, c1.instructions),
        server_instructions=_delta_int(si0, si1),
        cycles=_delta_int(c0.cycles, c1.cycles),
        cpu_ms=max(0, c1.cpu_ns - c0.cpu_ns) / 1_000_000,
        wall_ms=max(0, t1 - t0) / 1_000_000,
        server_ms=max(0.0, s1 - s0) if (s0 is not None and s1 is not None) else None,
    )


def _build_work_stats(samples: list[_WorkSample], repeats: int) -> WorkStats:
    instrs = [s.instructions for s in samples if s.instructions is not None]
    server_instrs = [s.server_instructions for s in samples if s.server_instructions is not None]
    cycles = [s.cycles for s in samples if s.cycles is not None]
    cpu_ms_list = [s.cpu_ms for s in samples]
    wall_ms_list = [s.wall_ms for s in samples]
    server_ms_list = [s.server_ms for s in samples if s.server_ms is not None]

    c_med = _median_int(instrs)
    s_med = _median_int(server_instrs)
    tot_med = (c_med + s_med) if (c_med is not None and s_med is not None) else c_med

    return WorkStats(
        instructions_median=c_med,
        instructions_iqr=_iqr_int(instrs),
        server_instructions_median=s_med,
        server_instructions_iqr=_iqr_int(server_instrs),
        total_instructions_median=tot_med,
        cycles_median=_median_int(cycles),
        cpu_ms_median=float(statistics.median(cpu_ms_list)),
        wall_ms_median=float(statistics.median(wall_ms_list)),
        wall_ms_iqr=float(_iqr(wall_ms_list)),
        server_ms_median=float(statistics.median(server_ms_list)) if server_ms_list else None,
        repeats=repeats,
    )


async def measure_work[T](
    fn: Callable[[], Awaitable[T]],
    *,
    before_each: Callable[[], Awaitable[None]] | None = None,
    verify: Callable[[T], None] | None = None,
    read_server_ms: Callable[[], float | None] | None = None,
    read_server_instr: Callable[[], int | None] | None = None,
    warmup: int = 3,
    repeats: int = 11,
) -> WorkStats:
    """Measure hardware CPU instructions, cycles, CPU/wall time, and optional PG server metrics."""
    await _run_warmup(fn, before_each=before_each, verify=verify, warmup=warmup)
    probe_ms = read_server_ms or (lambda: None)
    probe_instr = read_server_instr or (lambda: None)
    samples = [
        await _run_one_sample(
            fn,
            before_each=before_each,
            verify=verify,
            probe_ms=probe_ms,
            probe_instr=probe_instr,
        )
        for _ in range(repeats)
    ]
    return _build_work_stats(samples, repeats)


async def measure_memory[T](
    fn: Callable[[], Awaitable[T]],
    *,
    before_each: Callable[[], Awaitable[None]] | None = None,
    verify: Callable[[T], None] | None = None,
    rows: int = 0,
) -> MemoryStats:
    """Measure retained Python heap, peak Python heap, and native physical footprint delta."""
    if before_each is not None:
        await before_each()
    gc.collect()
    fp0 = read_counters().phys_footprint
    tracemalloc.start()
    try:
        m0, _ = tracemalloc.get_traced_memory()
        result = await fn()
        m1, peak = tracemalloc.get_traced_memory()
        fp1 = read_counters().phys_footprint
    finally:
        tracemalloc.stop()

    if verify is not None:
        verify(result)

    retained = max(0, m1 - m0)
    peak_py = max(0, peak - m0)
    phys_delta = max(0, fp1 - fp0)
    del result
    gc.collect()

    return MemoryStats(
        retained_py_bytes=retained,
        retained_bytes_per_row=(retained / rows) if rows > 0 else None,
        peak_py_bytes=peak_py,
        phys_delta_bytes=phys_delta,
    )
