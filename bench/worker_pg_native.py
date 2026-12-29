"""Worker runners for PostgreSQL-native benchmarks."""

import asyncio
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from bench.base import OrmAdapter
from bench.dataset import ScaleConfig, make_events
from bench.metrics import measure_memory, measure_work
from bench.pg_native_dataset import (
    make_get_or_create_dataset,
    make_job_tasks,
    make_latest_tariff_dataset,
)
from bench.proxy import PgWireProxy, WireStats, rewrite_dsn_for_proxy
from bench.server_counters import ServerProbes
from bench.stay_graph import BookingStatus, make_stay_graph_dataset
from bench.worker_stream_topn import EverydaySpec, measure_everyday_variant
from bench.worker_workflows import maybe_measure_native


async def _wire_with_setup(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    setup_fn: Any,
    run_fn: Any,
) -> WireStats:
    parsed = urlparse(dsn)
    proxy = PgWireProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    proxy_port = await proxy.start()
    proxy_dsn = rewrite_dsn_for_proxy(dsn, proxy_port)
    await adapter.close()
    try:
        await adapter.connect(proxy_dsn, schema)
        for _ in range(3):
            if setup_fn is not None:
                await setup_fn(adapter)
            await run_fn(adapter)
        if setup_fn is not None:
            await setup_fn(adapter)
        await asyncio.sleep(0.01)
        proxy.reset(capture_sql=False)
        await run_fn(adapter)
        await asyncio.sleep(0.01)
        return proxy.snapshot()
    finally:
        await adapter.close()
        await proxy.close()
        await adapter.connect(dsn, schema)


async def _run_pair(
    adapter: OrmAdapter,
    scenario: str,
    op: Any,
    probes: ServerProbes,
    cfg: ScaleConfig,
    *,
    rows: int,
    before_each: Any = None,
    verify: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    native = await maybe_measure_native(adapter, scenario, cfg)
    if native is not None:
        return dict(native["work"]), dict(native["memory"])
    work = await measure_work(
        op,
        before_each=before_each,
        verify=verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )
    mem = await measure_memory(op, before_each=before_each, verify=verify, rows=rows)
    return work.to_dict(), mem.to_dict()


async def run_copy_ingest(
    adapter: OrmAdapter, dsn: str, schema: str, cfg: ScaleConfig, probes: ServerProbes
) -> dict[str, Any]:
    events = make_events(cfg.copy_rows)

    def verify(n: int) -> None:
        assert n == cfg.copy_rows, f"copy_ingest inserted {n}, expected {cfg.copy_rows}"

    work_d, mem_d = await _run_pair(
        adapter,
        "copy_ingest",
        lambda: adapter.copy_ingest_events(events),
        probes,
        cfg,
        rows=cfg.copy_rows,
        before_each=adapter.clear_events,
        verify=verify,
    )
    wire = await _wire_with_setup(
        adapter,
        dsn,
        schema,
        lambda a: a.clear_events(),
        lambda a: a.copy_ingest_events(events),
    )
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


async def run_get_or_create_batch(
    adapter: OrmAdapter, dsn: str, schema: str, cfg: ScaleConfig, probes: ServerProbes
) -> dict[str, Any]:
    seed, batch, expected_skus = make_get_or_create_dataset(cfg.get_or_create_batch)

    async def reset() -> None:
        await adapter.clear_feed_items()
        await adapter.seed_feed_items(seed)

    def verify(rows: list[tuple[int, str]]) -> None:
        got = sorted(sku for _, sku in rows)
        assert got == expected_skus, (
            f"get_or_create_batch mismatch: {len(got)} vs {len(expected_skus)}"
        )

    work_d, mem_d = await _run_pair(
        adapter,
        "get_or_create_batch",
        lambda: adapter.get_or_create_feed_items(batch),
        probes,
        cfg,
        rows=len(batch),
        before_each=reset,
        verify=verify,
    )

    async def wire_reset(a: OrmAdapter) -> None:
        await a.clear_feed_items()
        await a.seed_feed_items(seed)

    wire = await _wire_with_setup(
        adapter, dsn, schema, wire_reset, lambda a: a.get_or_create_feed_items(batch)
    )
    result: dict[str, Any] = {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}
    ev = await measure_everyday_variant(
        adapter,
        dsn,
        schema,
        cfg,
        probes,
        EverydaySpec(
            scenario="get_or_create_batch",
            op=lambda: adapter.get_or_create_feed_items_everyday(batch),
            wire_run=lambda a: a.get_or_create_feed_items_everyday(batch),
            verify=verify,
            rows=len(batch),
            wire_audit=_wire_with_setup,
            before_each=reset,
            wire_setup=wire_reset,
        ),
    )
    if ev is not None:
        result["everyday_variant"] = ev
    return result


async def run_work_queue_claim(
    adapter: OrmAdapter, dsn: str, schema: str, cfg: ScaleConfig, probes: ServerProbes
) -> dict[str, Any]:
    tasks = make_job_tasks(cfg.queue_tasks)
    await adapter.clear_job_tasks()
    await adapter.seed_job_tasks(tasks)
    k = cfg.queue_claim_batch

    def verify(rows: list[tuple[int, str]]) -> None:
        assert len(rows) == k, f"work_queue_claim got {len(rows)}, expected {k}"

    work_d, mem_d = await _run_pair(
        adapter,
        "work_queue_claim",
        lambda: adapter.claim_job_batch("housekeeping", "worker-1", k),
        probes,
        cfg,
        rows=k,
        before_each=adapter.reset_claimed_tasks,
        verify=verify,
    )
    wire = await _wire_with_setup(
        adapter,
        dsn,
        schema,
        lambda a: a.reset_claimed_tasks(),
        lambda a: a.claim_job_batch("housekeeping", "worker-1", k),
    )
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


async def run_nested_m2m_api(
    adapter: OrmAdapter, dsn: str, schema: str, cfg: ScaleConfig, probes: ServerProbes
) -> dict[str, Any]:
    ds = make_stay_graph_dataset(
        n_regions=cfg.stay_regions,
        n_dorms=cfg.stay_dorms,
        n_rooms=cfg.stay_rooms,
        n_guests=cfg.stay_guests,
        n_bookings=cfg.stay_bookings,
        charges_per_booking=cfg.stay_charges_per_booking,
        payments_per_booking=cfg.stay_payments_per_booking,
    )
    expected_confirmed = sum(1 for b in ds.bookings if b.status_id == int(BookingStatus.CONFIRMED))
    await adapter.clear_booking_companions()
    await adapter.clear_stay_graph()
    await adapter.seed_stay_graph(ds)
    await adapter.seed_booking_companions(2)

    def verify(rows: Any) -> None:
        assert len(rows) == expected_confirmed, (
            f"nested_m2m_api got {len(rows)}, expected {expected_confirmed}"
        )

    work_d, mem_d = await _run_pair(
        adapter,
        "nested_m2m_api",
        adapter.load_nested_m2m_bookings,
        probes,
        cfg,
        rows=expected_confirmed,
        verify=verify,
    )
    wire = await _wire_with_setup(
        adapter, dsn, schema, None, lambda a: a.load_nested_m2m_bookings()
    )
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


async def run_distinct_on_latest(
    adapter: OrmAdapter, dsn: str, schema: str, cfg: ScaleConfig, probes: ServerProbes
) -> dict[str, Any]:
    quotes, expected = make_latest_tariff_dataset(cfg.distinct_sites, cfg.distinct_quotes_per_site)
    await adapter.clear_tariff_data()
    await adapter.seed_tariff_quotes(quotes)

    def verify(rows: Any) -> None:
        got = [(int(r.site_num), Decimal(r.nightly_rate)) for r in rows]
        assert got == expected, f"distinct_on_latest mismatch: got {len(got)} vs {len(expected)}"

    work_d, mem_d = await _run_pair(
        adapter,
        "distinct_on_latest",
        adapter.query_latest_tariffs,
        probes,
        cfg,
        rows=len(expected),
        verify=verify,
    )
    wire = await _wire_with_setup(adapter, dsn, schema, None, lambda a: a.query_latest_tariffs())
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


PG_NATIVE_SCENARIO_NAMES: tuple[str, ...] = (
    "copy_ingest",
    "get_or_create_batch",
    "work_queue_claim",
    "nested_m2m_api",
    "distinct_on_latest",
)
PG_NATIVE_RUNNERS = {
    "copy_ingest": run_copy_ingest,
    "get_or_create_batch": run_get_or_create_batch,
    "work_queue_claim": run_work_queue_claim,
    "nested_m2m_api": run_nested_m2m_api,
    "distinct_on_latest": run_distinct_on_latest,
}
