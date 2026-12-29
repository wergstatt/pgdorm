"""Worker runners for Workloads 14 & 15 (The Multi-Step Workflow)."""

import asyncio
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, cast
from urllib.parse import urlparse

from bench.base import OrmAdapter
from bench.dataset import EVERYDAY_DOCS, ScaleConfig
from bench.metrics import measure_memory, measure_work
from bench.proxy import PgWireProxy, WireStats, rewrite_dsn_for_proxy
from bench.server_counters import ServerProbes
from bench.stay_graph import BookingStatus, make_stay_graph_dataset


async def measure_wire(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    run_fn: Callable[[OrmAdapter], Any],
) -> WireStats:
    parsed = urlparse(dsn)
    proxy = PgWireProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    proxy_port = await proxy.start()
    proxy_dsn = rewrite_dsn_for_proxy(dsn, proxy_port)
    await adapter.close()
    try:
        await adapter.connect(proxy_dsn, schema)
        for _ in range(2):
            await run_fn(adapter)
        await asyncio.sleep(0.01)
        proxy.reset(capture_sql=False)
        await run_fn(adapter)
        await asyncio.sleep(0.01)
        return proxy.snapshot()
    finally:
        await adapter.close()
        await proxy.close()
        await adapter.connect(dsn, schema)


async def _ensure_workflow_seeded(adapter: OrmAdapter, cfg: ScaleConfig) -> tuple[int, int, int]:
    dataset = make_stay_graph_dataset(
        n_regions=cfg.stay_regions,
        n_dorms=cfg.stay_dorms,
        n_rooms=cfg.stay_rooms,
        n_guests=cfg.stay_guests,
        n_bookings=cfg.stay_bookings,
        charges_per_booking=cfg.stay_charges_per_booking,
        payments_per_booking=cfg.stay_payments_per_booking,
    )
    await adapter.clear_stay_graph()
    await adapter.seed_stay_graph(dataset)
    return await adapter.list_stay_workflow_seeds()


async def maybe_measure_native(
    adapter: OrmAdapter, scenario: str, cfg: ScaleConfig
) -> dict[str, Any] | None:
    """Delegate work/memory measurement to a native Rust adapter binary when available."""
    fn = getattr(adapter, "measure_native", None)
    if not callable(fn):
        return None
    coro = cast(Callable[[str, ScaleConfig], Awaitable[dict[str, Any]]], fn)(scenario, cfg)
    return await coro


async def run_workflow_checkin(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    """Workload 14: 2-wave read -> Python billing -> write check-in workflow (9 SQL statements)."""
    guest_id, assignment_id, _ = await _ensure_workflow_seeded(adapter, cfg)
    seq = 0

    def next_ref() -> str:
        nonlocal seq
        seq += 1
        return f"WF-CHK-{seq:06d}"

    def verify(res: tuple[int, Decimal]) -> None:
        bid, total = res
        if bid <= 0 or total <= Decimal("0.00"):
            msg = f"bad workflow_checkin result: {res!r}"
            raise AssertionError(msg)

    async def op() -> tuple[int, Decimal]:
        return await adapter.workflow_checkin(guest_id, assignment_id, next_ref(), 3)

    native = await maybe_measure_native(adapter, "workflow_checkin", cfg)
    if native is not None:
        work_d, mem_d = native["work"], native["memory"]
    else:
        work = await measure_work(
            op,
            verify=verify,
            read_server_ms=probes.read_ms,
            read_server_instr=probes.read_instr,
            warmup=cfg.warmup,
            repeats=cfg.repeats,
        )
        mem = await measure_memory(op, verify=verify, rows=6)
        work_d, mem_d = work.to_dict(), mem.to_dict()
    wire = await measure_wire(
        adapter,
        dsn,
        schema,
        lambda a: a.workflow_checkin(guest_id, assignment_id, next_ref(), 3),
    )
    out: dict[str, Any] = {
        "work": work_d,
        "memory": mem_d,
        "wire": wire.to_dict(),
    }

    try:
        verify(await adapter.workflow_checkin_prepared(guest_id, assignment_id, next_ref(), 3))
    except NotImplementedError:
        pass
    else:

        async def prep_op() -> tuple[int, Decimal]:
            return await adapter.workflow_checkin_prepared(guest_id, assignment_id, next_ref(), 3)

        prep_work = await measure_work(
            prep_op,
            verify=verify,
            read_server_ms=probes.read_ms,
            read_server_instr=probes.read_instr,
            warmup=cfg.warmup,
            repeats=cfg.repeats,
        )
        prep_mem = await measure_memory(prep_op, verify=verify, rows=6)
        prep_wire = await measure_wire(
            adapter,
            dsn,
            schema,
            lambda a: a.workflow_checkin_prepared(guest_id, assignment_id, next_ref(), 3),
        )
        out["prepared_variant"] = {
            "work": prep_work.to_dict(),
            "memory": prep_mem.to_dict(),
            "wire": prep_wire.to_dict(),
        }

    try:
        verify(await adapter.workflow_checkin_everyday(guest_id, assignment_id, next_ref(), 3))
    except NotImplementedError:
        return out

    async def ev_op() -> tuple[int, Decimal]:
        return await adapter.workflow_checkin_everyday(guest_id, assignment_id, next_ref(), 3)

    ev_work = await measure_work(
        ev_op,
        verify=verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )
    ev_mem = await measure_memory(ev_op, verify=verify, rows=6)
    ev_wire = await measure_wire(
        adapter,
        dsn,
        schema,
        lambda a: a.workflow_checkin_everyday(guest_id, assignment_id, next_ref(), 3),
    )
    meta = EVERYDAY_DOCS.get((adapter.name, "workflow_checkin"), {})
    out["everyday_variant"] = {
        "work": ev_work.to_dict(),
        "memory": ev_mem.to_dict(),
        "wire": ev_wire.to_dict(),
        **meta,
    }
    return out


async def run_workflow_escalation(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    """Workload 15: 6-hop strictly data-dependent escalation workflow (honest network floor)."""
    _, _, booking_id = await _ensure_workflow_seeded(adapter, cfg)

    def verify(res: tuple[int, Decimal, int]) -> None:
        cid, surcharge, status_id = res
        valid_statuses = (
            int(BookingStatus.ESCALATED_STANDARD),
            int(BookingStatus.ESCALATED_PRIORITY),
        )
        if cid <= 0 or surcharge <= Decimal("0.00") or status_id not in valid_statuses:
            msg = f"bad workflow_escalation result: {res!r}"
            raise AssertionError(msg)

    async def op() -> tuple[int, Decimal, int]:
        return await adapter.workflow_escalation(booking_id)

    native = await maybe_measure_native(adapter, "workflow_escalation", cfg)
    if native is not None:
        work_d, mem_d = native["work"], native["memory"]
    else:
        work = await measure_work(
            op,
            verify=verify,
            read_server_ms=probes.read_ms,
            read_server_instr=probes.read_instr,
            warmup=cfg.warmup,
            repeats=cfg.repeats,
        )
        mem = await measure_memory(op, verify=verify, rows=6)
        work_d, mem_d = work.to_dict(), mem.to_dict()
    wire = await measure_wire(adapter, dsn, schema, lambda a: a.workflow_escalation(booking_id))
    return {
        "work": work_d,
        "memory": mem_d,
        "wire": wire.to_dict(),
    }


WORKFLOW_SCENARIO_NAMES: tuple[str, ...] = ("workflow_checkin", "workflow_escalation")
WORKFLOW_RUNNERS = {
    "workflow_checkin": run_workflow_checkin,
    "workflow_escalation": run_workflow_escalation,
}
