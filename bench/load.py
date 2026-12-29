"""Concurrent multi-client load harness over real network delay.

Pre-warms every pool connection before starting the measurement window, runs parallel
clients (asyncio tasks for async ORMs, or 1 OS thread + 1 persistent connection per client
for sync ORMs such as Django), and reports measured throughput (`ops/s`), latency
percentiles (`p50`/`p95` ms), wire RTTs per operation, client CPU per operation, and the
measured `SELECT 1` ping through the same proxy.
"""

import asyncio
import concurrent.futures
import contextlib
import itertools
import math
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from bench.metrics import read_counters
from bench.proxy import WireStats


@dataclass(frozen=True, kw_only=True, slots=True)
class LoadConfig:
    """Parameters governing one concurrent load measurement pass."""

    clients: int
    pool_size: int
    duration_s: float
    warmup_s: float
    rtt_delay_ms: float = 0.0


@dataclass(frozen=True, kw_only=True, slots=True)
class LoadStats:
    """Measured concurrent throughput, latency distribution, RTTs, and client CPU."""

    ops: int
    elapsed_s: float
    ops_per_sec: float
    p50_ms: float
    p95_ms: float
    rtts_per_op: float
    client_cpu_ms_per_op: float
    client_instr_per_op: int | None
    measured_ping_ms: float
    clients: int
    pool_size: int
    rtt_delay_ms: float
    extra: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ops": self.ops,
            "elapsed_s": round(self.elapsed_s, 4),
            "ops_per_sec": round(self.ops_per_sec, 2),
            "p50_ms": round(self.p50_ms, 3),
            "p95_ms": round(self.p95_ms, 3),
            "rtts_per_op": round(self.rtts_per_op, 2),
            "client_cpu_ms_per_op": round(self.client_cpu_ms_per_op, 4),
            "client_instr_per_op": self.client_instr_per_op,
            "measured_ping_ms": round(self.measured_ping_ms, 3),
            "clients": self.clients,
            "pool_size": self.pool_size,
            "rtt_delay_ms": round(self.rtt_delay_ms, 3),
        }
        if self.extra:
            out.update(self.extra)
        return out


def percentile_ms(sorted_samples: Sequence[float], pct: float) -> float:
    """Return the `pct` (0..100) nearest-rank percentile of a sorted non-empty list."""
    if not sorted_samples:
        return 0.0
    n = len(sorted_samples)
    idx = max(0, min(n - 1, math.ceil((pct / 100.0) * n) - 1))
    return float(sorted_samples[idx])


def _finalize_stats(
    latencies_ms: list[float],
    *,
    elapsed_s: float,
    wire: WireStats,
    cpu_delta_ms: float,
    instr_delta: int | None,
    measured_ping_ms: float,
    cfg: LoadConfig,
    extra: dict[str, Any] | None = None,
) -> LoadStats:
    ops = len(latencies_ms)
    latencies_ms.sort()
    eff_elapsed = max(elapsed_s, 1e-9)
    ops_per_sec = ops / eff_elapsed
    rtts_per_op = (wire.rtts / ops) if ops > 0 else 0.0
    cpu_per_op = (cpu_delta_ms / ops) if ops > 0 else 0.0
    instr_per_op = round(instr_delta / ops) if (instr_delta is not None and ops > 0) else None
    return LoadStats(
        ops=ops,
        elapsed_s=eff_elapsed,
        ops_per_sec=ops_per_sec,
        p50_ms=percentile_ms(latencies_ms, 50.0),
        p95_ms=percentile_ms(latencies_ms, 95.0),
        rtts_per_op=rtts_per_op,
        client_cpu_ms_per_op=cpu_per_op,
        client_instr_per_op=instr_per_op,
        measured_ping_ms=measured_ping_ms,
        clients=cfg.clients,
        pool_size=cfg.pool_size,
        rtt_delay_ms=cfg.rtt_delay_ms,
        extra=extra,
    )


async def measure_async_load(
    op: Callable[[int], Awaitable[Any]],
    *,
    cfg: LoadConfig,
    reset_proxy: Callable[[], Awaitable[None]],
    snapshot_proxy: Callable[[], Awaitable[WireStats]],
    measured_ping_ms: float,
    verify: Callable[[Any], None] | None = None,
    on_before_window: Callable[[], Awaitable[None]] | None = None,
) -> LoadStats:
    """Measure concurrent asyncio clients against an async ORM pool."""
    seq = itertools.count(1)
    # Pre-warm every pool slot concurrently so connection setup & PREPARE stay outside the window.
    warm_workers = max(cfg.clients, cfg.pool_size)
    warm_stop = time.perf_counter() + max(0.05, cfg.warmup_s)

    async def _warm_worker() -> None:
        first = True
        while first or time.perf_counter() < warm_stop:
            first = False
            res = await op(next(seq))
            if verify is not None:
                verify(res)

    await asyncio.gather(*(_warm_worker() for _ in range(warm_workers)))
    if on_before_window is not None:
        await on_before_window()
    await asyncio.sleep(0.01)
    await reset_proxy()

    latencies_ms: list[float] = []
    c0 = read_counters()
    t_start = time.perf_counter()
    deadline = t_start + cfg.duration_s

    async def _client_worker() -> None:
        local_lats: list[float] = []
        while time.perf_counter() < deadline:
            t0 = time.perf_counter_ns()
            res = await op(next(seq))
            elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
            if verify is not None:
                verify(res)
            local_lats.append(elapsed_ms)
        latencies_ms.extend(local_lats)

    await asyncio.gather(*(_client_worker() for _ in range(cfg.clients)))
    elapsed_s = time.perf_counter() - t_start
    c1 = read_counters()
    await asyncio.sleep(0.01)
    wire = await snapshot_proxy()

    cpu_delta_ms = (c1.cpu_ns - c0.cpu_ns) / 1e6
    instr_delta = (
        max(0, c1.instructions - c0.instructions)
        if (c0.instructions is not None and c1.instructions is not None)
        else None
    )
    return _finalize_stats(
        latencies_ms,
        elapsed_s=elapsed_s,
        wire=wire,
        cpu_delta_ms=cpu_delta_ms,
        instr_delta=instr_delta,
        measured_ping_ms=measured_ping_ms,
        cfg=cfg,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _ThreadSync:
    warm_barrier: threading.Barrier
    start_gate: threading.Event
    stop_flag: threading.Event
    per_thread_lats: list[list[float]]
    errors: list[BaseException]


def _make_thread_worker(
    sync_op: Callable[[int], Any],
    *,
    cfg: LoadConfig,
    next_seq: Callable[[], int],
    sync: _ThreadSync,
    verify: Callable[[Any], None] | None,
    thread_cleanup: Callable[[], None] | None,
) -> Callable[[int], None]:
    def _thread_worker(idx: int) -> None:
        try:
            warm_end = time.perf_counter() + max(0.05, cfg.warmup_s)
            first = True
            while first or time.perf_counter() < warm_end:
                first = False
                res = sync_op(next_seq())
                if verify is not None:
                    verify(res)
            sync.warm_barrier.wait()
            sync.start_gate.wait()
            local_lats = sync.per_thread_lats[idx]
            while not sync.stop_flag.is_set():
                t0 = time.perf_counter_ns()
                res = sync_op(next_seq())
                elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
                if verify is not None:
                    verify(res)
                local_lats.append(elapsed_ms)
        except BaseException as exc:  # noqa: BLE001 — surface thread failures to caller
            sync.errors.append(exc)
            with contextlib.suppress(threading.BrokenBarrierError):
                sync.warm_barrier.abort()
        finally:
            if thread_cleanup is not None:
                with contextlib.suppress(Exception):
                    thread_cleanup()

    return _thread_worker


async def measure_threaded_load(
    sync_op: Callable[[int], Any],
    *,
    cfg: LoadConfig,
    reset_proxy: Callable[[], Awaitable[None]],
    snapshot_proxy: Callable[[], Awaitable[WireStats]],
    measured_ping_ms: float,
    verify: Callable[[Any], None] | None = None,
    on_before_window: Callable[[], Awaitable[None]] | None = None,
    thread_cleanup: Callable[[], None] | None = None,
) -> LoadStats:
    """Measure concurrent OS threads (1 persistent connection per client) for sync ORMs."""
    seq = itertools.count(1)
    seq_lock = threading.Lock()

    def _next_seq() -> int:
        with seq_lock:
            return next(seq)

    sync = _ThreadSync(
        warm_barrier=threading.Barrier(cfg.clients + 1),
        start_gate=threading.Event(),
        stop_flag=threading.Event(),
        per_thread_lats=[[] for _ in range(cfg.clients)],
        errors=[],
    )
    worker = _make_thread_worker(
        sync_op,
        cfg=cfg,
        next_seq=_next_seq,
        sync=sync,
        verify=verify,
        thread_cleanup=thread_cleanup,
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.clients) as pool:
        futs = [pool.submit(worker, i) for i in range(cfg.clients)]
        await asyncio.to_thread(sync.warm_barrier.wait)
        if sync.errors:
            raise sync.errors[0]
        if on_before_window is not None:
            await on_before_window()
        await asyncio.sleep(0.01)
        await reset_proxy()

        c0 = read_counters()
        t_start = time.perf_counter()
        sync.start_gate.set()
        await asyncio.sleep(cfg.duration_s)
        sync.stop_flag.set()
        await asyncio.to_thread(concurrent.futures.wait, futs)
        elapsed_s = time.perf_counter() - t_start
        c1 = read_counters()

    if sync.errors:
        raise sync.errors[0]
    await asyncio.sleep(0.01)
    wire = await snapshot_proxy()
    all_lats = [v for batch in sync.per_thread_lats for v in batch]
    cpu_delta_ms = (c1.cpu_ns - c0.cpu_ns) / 1e6
    instr_delta = (
        max(0, c1.instructions - c0.instructions)
        if (c0.instructions is not None and c1.instructions is not None)
        else None
    )
    return _finalize_stats(
        all_lats,
        elapsed_s=elapsed_s,
        wire=wire,
        cpu_delta_ms=cpu_delta_ms,
        instr_delta=instr_delta,
        measured_ping_ms=measured_ping_ms,
        cfg=cfg,
    )
