"""Subprocess worker runners for `stream_export` and `nested_top_n`."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from bench.base import OrmAdapter, verify_nested_top_n, verify_stream_summary
from bench.dataset import EVERYDAY_DOCS, ScaleConfig, StreamSummary, make_events
from bench.metrics import measure_memory, measure_work
from bench.proxy import WireStats
from bench.server_counters import ServerProbes

type WireAuditFn = Callable[..., Awaitable[WireStats]]

STREAM_TOPN_SCENARIO_NAMES: tuple[str, ...] = (
    "stream_export",
    "nested_top_n",
)


@dataclass(frozen=True, kw_only=True, slots=True)
class EverydaySpec:
    """Operation, verifier, and wire hooks for a docs-first everyday peer variant."""

    scenario: str
    op: Callable[[], Awaitable[Any]]
    wire_run: Callable[[OrmAdapter], Awaitable[Any]]
    verify: Callable[[Any], None]
    rows: int
    wire_audit: WireAuditFn
    before_each: Callable[[], Awaitable[Any]] | None = None
    wire_setup: Callable[[OrmAdapter], Awaitable[Any]] | None = None


async def measure_everyday_variant(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
    spec: EverydaySpec,
) -> dict[str, Any] | None:
    """Measure an optional docs-first everyday variant for detail-page comparison."""
    try:
        if spec.before_each is not None:
            await spec.before_each()
        probe_res = await spec.op()
    except NotImplementedError:
        return None
    spec.verify(probe_res)
    work_ev = await measure_work(
        spec.op,
        before_each=spec.before_each,
        verify=spec.verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )
    mem_ev = await measure_memory(
        spec.op, before_each=spec.before_each, verify=spec.verify, rows=spec.rows
    )
    wire_ev = await spec.wire_audit(adapter, dsn, schema, spec.wire_setup, spec.wire_run)
    meta = EVERYDAY_DOCS.get((adapter.name, spec.scenario), {})
    return {
        "work": work_ev.to_dict(),
        "memory": mem_ev.to_dict(),
        "wire": wire_ev.to_dict(),
        **meta,
    }


async def run_stream_export(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
    wire_audit: WireAuditFn,
) -> dict[str, Any]:
    events = make_events(cfg.stream_rows)
    expected_count = len(events)
    expected_cats = len({e.category for e in events})
    expected_total = sum((e.amount for e in events), Decimal("0.00"))

    await adapter.clear_events()
    await adapter.copy_ingest_events(events)

    # Probe availability first; ORMs without a real server-side streaming API report not_available.
    try:
        probe_res = await adapter.stream_events(cfg.stream_batch_sizes[0])
    except NotImplementedError:
        return {
            "not_available": True,
            "reason": "ORM does not expose a server-side cursor or streaming row API.",
        }
    verify_stream_summary(
        probe_res,
        expected_count=expected_count,
        expected_categories=expected_cats,
        expected_total=expected_total,
    )

    by_batch: dict[str, dict[str, Any]] = {}
    best_key = ""
    best_ms = float("inf")
    for bsz in cfg.stream_batch_sizes:
        first_batches: list[float] = []

        async def _op(batch_size: int = bsz, sink: list[float] = first_batches) -> StreamSummary:
            res = await adapter.stream_events(batch_size)
            sink.append(res.first_batch_ms)
            return res

        def _verify(res: StreamSummary) -> None:
            verify_stream_summary(
                res,
                expected_count=expected_count,
                expected_categories=expected_cats,
                expected_total=expected_total,
            )

        work = await measure_work(
            _op,
            verify=_verify,
            read_server_ms=probes.read_ms,
            read_server_instr=probes.read_instr,
            warmup=cfg.warmup,
            repeats=cfg.repeats,
        )
        mem = await measure_memory(_op, verify=_verify, rows=expected_count)

        async def _wire_run(a: OrmAdapter, batch_size: int = bsz) -> None:
            _verify(await a.stream_events(batch_size))

        wire = await wire_audit(adapter, dsn, schema, None, _wire_run)
        med_first = sorted(first_batches)[len(first_batches) // 2] if first_batches else 0.0
        entry = {
            "batch_size": bsz,
            "first_batch_ms": round(med_first, 3),
            "work": work.to_dict(),
            "memory": mem.to_dict(),
            "wire": wire.to_dict(),
        }
        key = str(bsz)
        by_batch[key] = entry
        score_ms = float(entry["work"]["wall_ms_median"])
        if score_ms < best_ms:
            best_ms = score_ms
            best_key = key

    winner = by_batch[best_key]
    return {
        "batch_size": winner["batch_size"],
        "first_batch_ms": winner["first_batch_ms"],
        "work": winner["work"],
        "memory": winner["memory"],
        "wire": winner["wire"],
        "by_batch_size": by_batch,
    }


async def run_nested_top_n(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
    wire_audit: WireAuditFn,
) -> dict[str, Any]:
    await adapter.clear_booking_companions()
    await adapter.seed_top_n_dataset(
        cfg.top_n_guests, cfg.top_n_bookings_per_guest, cfg.top_n_charges_per_booking
    )
    expected_rows = cfg.top_n_guests * cfg.top_n_limit * (1 + cfg.top_n_charges_per_booking)

    async def op() -> Any:
        return await adapter.query_nested_top_n(cfg.top_n_limit)

    def verify(rows: Any) -> None:
        verify_nested_top_n(
            rows,
            expected_guests=cfg.top_n_guests,
            expected_limit=cfg.top_n_limit,
            expected_charges=cfg.top_n_charges_per_booking,
        )

    work = await measure_work(
        op,
        verify=verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )
    mem = await measure_memory(op, verify=verify, rows=expected_rows)

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.query_nested_top_n(cfg.top_n_limit))

    wire = await wire_audit(adapter, dsn, schema, None, wire_run)
    explain_rows = await adapter.explain_nested_top_n_rows(cfg.top_n_limit)
    result: dict[str, Any] = {
        "work": work.to_dict(),
        "memory": mem.to_dict(),
        "wire": wire.to_dict(),
        "explain_rows_read": explain_rows,
    }

    # Optional everyday (docs-first) variant for SQLAlchemy 2 & Django ORM.
    try:
        probe_ev = await adapter.query_nested_top_n_everyday(cfg.top_n_limit)
    except NotImplementedError:
        return result
    verify(probe_ev)

    async def op_ev() -> Any:
        return await adapter.query_nested_top_n_everyday(cfg.top_n_limit)

    work_ev = await measure_work(
        op_ev,
        verify=verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )
    mem_ev = await measure_memory(op_ev, verify=verify, rows=expected_rows)

    async def wire_run_ev(a: OrmAdapter) -> None:
        verify(await a.query_nested_top_n_everyday(cfg.top_n_limit))

    wire_ev = await wire_audit(adapter, dsn, schema, None, wire_run_ev)
    meta = EVERYDAY_DOCS.get((adapter.name, "nested_top_n"), {})
    result["everyday_variant"] = {
        "work": work_ev.to_dict(),
        "memory": mem_ev.to_dict(),
        "wire": wire_ev.to_dict(),
        **meta,
    }
    return result
