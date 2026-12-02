"""Worker runners for Workloads 12 & 13 (honest everyday ORM trade-offs)."""

import asyncio
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse, urlunparse

from bench.base import OrmAdapter
from bench.dataset import ScaleConfig
from bench.metrics import measure_memory, measure_work
from bench.proxy import PgWireProxy, WireStats
from bench.server_counters import ServerProbes
from bench.stay_graph import make_stay_graph_dataset


def rewrite_dsn_for_proxy(dsn: str, proxy_port: int) -> str:
    parsed = urlparse(dsn)
    auth = ""
    if parsed.username:
        auth = parsed.username
        if parsed.password is not None:
            auth += f":{parsed.password}"
        auth += "@"
    return urlunparse(parsed._replace(netloc=f"{auth}127.0.0.1:{proxy_port}"))


async def _measure_wire(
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


async def _ensure_guests_seeded(adapter: OrmAdapter, cfg: ScaleConfig, needed: int) -> list[int]:
    ids = await adapter.list_stay_guest_ids(needed)
    if len(ids) >= needed:
        return ids[:needed]
    dataset = make_stay_graph_dataset(
        n_regions=cfg.stay_regions,
        n_dorms=cfg.stay_dorms,
        n_rooms=cfg.stay_rooms,
        n_guests=max(cfg.stay_guests, needed),
        n_bookings=cfg.stay_bookings,
        charges_per_booking=cfg.stay_charges_per_booking,
        payments_per_booking=cfg.stay_payments_per_booking,
    )
    await adapter.clear_stay_graph()
    await adapter.seed_stay_graph(dataset)
    ids = await adapter.list_stay_guest_ids(needed)
    if len(ids) < needed:
        msg = f"expected >= {needed} seeded stay_guest rows, got {len(ids)}"
        raise AssertionError(msg)
    return ids[:needed]


async def run_point_lookup(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    """Workload 12: N sequential ad-hoc 1-row PK lookups (no batching, fresh query each call)."""
    ids = await _ensure_guests_seeded(adapter, cfg, cfg.point_lookup_count)
    expected_len = len(ids)

    def verify(names: list[str]) -> None:
        if len(names) != expected_len or any(not n for n in names):
            msg = f"point_lookup expected {expected_len} names, got {len(names)}"
            raise AssertionError(msg)

    async def op() -> list[str]:
        return await adapter.point_lookup_guests(ids)

    work = await measure_work(
        op,
        verify=verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )
    mem = await measure_memory(op, verify=verify, rows=expected_len)
    wire = await _measure_wire(adapter, dsn, schema, lambda a: a.point_lookup_guests(ids))
    out: dict[str, Any] = {
        "work": work.to_dict(),
        "memory": mem.to_dict(),
        "wire": wire.to_dict(),
    }

    try:
        verify(await adapter.point_lookup_guests_prepared(ids))
    except NotImplementedError:
        return out

    async def prep_op() -> list[str]:
        return await adapter.point_lookup_guests_prepared(ids)

    prep_work = await measure_work(
        prep_op,
        verify=verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )
    prep_wire = await _measure_wire(
        adapter, dsn, schema, lambda a: a.point_lookup_guests_prepared(ids)
    )
    out["prepared_variant"] = {"work": prep_work.to_dict(), "wire": prep_wire.to_dict()}
    return out


async def run_identity_map_read(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    """Workload 13: 3 layered service helpers fetching the same M PKs inside one transaction."""
    ids = await _ensure_guests_seeded(adapter, cfg, cfg.identity_map_ids)
    expected_len = len(ids) * 3

    def verify(names: list[str]) -> None:
        if len(names) != expected_len or any(not n for n in names):
            msg = f"identity_map_read expected {expected_len} names, got {len(names)}"
            raise AssertionError(msg)

    async def op() -> list[str]:
        return await adapter.repeated_pk_service_reads(ids)

    work = await measure_work(
        op,
        verify=verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )
    mem = await measure_memory(op, verify=verify, rows=expected_len)
    wire = await _measure_wire(adapter, dsn, schema, lambda a: a.repeated_pk_service_reads(ids))
    return {
        "work": work.to_dict(),
        "memory": mem.to_dict(),
        "wire": wire.to_dict(),
    }


TRADEOFF_SCENARIO_NAMES: tuple[str, ...] = ("point_lookup", "identity_map_read")
TRADEOFF_RUNNERS = {
    "point_lookup": run_point_lookup,
    "identity_map_read": run_identity_map_read,
}
