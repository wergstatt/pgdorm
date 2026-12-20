"""Worker runner for Workload 11: 7-table Elephant Dormitory Stay Graph."""

import asyncio
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlparse

from bench.base import OrmAdapter
from bench.dataset import ScaleConfig
from bench.metrics import measure_memory, measure_work
from bench.proxy import PgWireProxy, WireStats, normalize_sql_shape, rewrite_dsn_for_proxy
from bench.server_counters import ServerProbes
from bench.stay_graph import (
    TARGET_REGION_CODES,
    expected_stay_graph_digest,
    make_stay_graph_dataset,
    verify_stay_graph,
)
from bench.worker_workflows import maybe_measure_native


async def _wire_audit_stay(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    run_fn: Callable[[OrmAdapter], Any],
) -> tuple[WireStats, int]:
    """Measure wire RTTs for target query and count distinct SQL shapes across 2 parent counts."""
    parsed = urlparse(dsn)
    proxy = PgWireProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    proxy_port = await proxy.start()
    proxy_dsn = rewrite_dsn_for_proxy(dsn, proxy_port)
    await adapter.close()
    try:
        await adapter.connect(proxy_dsn, schema)
        for _ in range(3):
            await run_fn(adapter)

        await asyncio.sleep(0.01)
        proxy.reset(capture_sql=False)
        await run_fn(adapter)
        await asyncio.sleep(0.01)
        wire = proxy.snapshot()

        # Plan-hygiene audit: capture distinct SQL shapes across 1 region vs 2 regions
        # on a fresh connection so driver-level prepared statement caches do not hide shapes.
        await adapter.close()
        await adapter.connect(proxy_dsn, schema)
        await asyncio.sleep(0.01)
        proxy.reset(capture_sql=True)
        await adapter.load_deep_stay_graph(("REG-00",))
        await adapter.load_deep_stay_graph(TARGET_REGION_CODES)
        await asyncio.sleep(0.01)
        shape_snap = proxy.snapshot()
        select_shapes = {
            normalize_sql_shape(sql)
            for sql in shape_snap.sql_statements
            if "SELECT" in sql.upper()
            and any(tbl in sql.upper() for tbl in ("BOOKING", "CHARGE", "PAYMENT"))
        }
        return wire, len(select_shapes)
    finally:
        await adapter.close()
        await proxy.close()
        await adapter.connect(dsn, schema)


async def run_deep_join_graph(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    dataset = make_stay_graph_dataset(
        n_regions=cfg.stay_regions,
        n_dorms=cfg.stay_dorms,
        n_rooms=cfg.stay_rooms,
        n_guests=cfg.stay_guests,
        n_bookings=cfg.stay_bookings,
        charges_per_booking=cfg.stay_charges_per_booking,
        payments_per_booking=cfg.stay_payments_per_booking,
    )
    expected = expected_stay_graph_digest(dataset, TARGET_REGION_CODES)
    await adapter.clear_stay_graph()
    await adapter.seed_stay_graph(dataset)

    async def op() -> Sequence[Any]:
        return await adapter.load_deep_stay_graph(TARGET_REGION_CODES)

    def verify(stays: Sequence[Any]) -> None:
        verify_stay_graph(stays, expected)

    native = await maybe_measure_native(adapter, "deep_join_graph", cfg)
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
        mem = await measure_memory(op, verify=verify, rows=len(expected))
        work_d, mem_d = work.to_dict(), mem.to_dict()

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.load_deep_stay_graph(TARGET_REGION_CODES))

    wire, sql_shapes = await _wire_audit_stay(adapter, dsn, schema, wire_run)
    return {
        "work": work_d,
        "memory": mem_d,
        "wire": wire.to_dict(),
        "plan_hygiene": {
            "select_sql_shapes": sql_shapes,
            "stays_returned": len(expected),
        },
    }
