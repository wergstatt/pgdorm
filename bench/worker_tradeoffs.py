"""Worker runners for Workloads 12 & 13 (honest everyday ORM trade-offs)."""

from typing import Any

from bench.base import OrmAdapter
from bench.dataset import ScaleConfig
from bench.metrics import measure_memory, measure_work
from bench.server_counters import ServerProbes
from bench.stay_graph import make_stay_graph_dataset
from bench.worker_workflows import (
    WORKFLOW_RUNNERS,
    WORKFLOW_SCENARIO_NAMES,
    maybe_measure_native,
    measure_wire,
)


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
        msg = f"expected >= {needed} seeded guest rows, got {len(ids)}"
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

    native = await maybe_measure_native(adapter, "point_lookup", cfg)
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
        mem = await measure_memory(op, verify=verify, rows=expected_len)
        work_d, mem_d = work.to_dict(), mem.to_dict()
    wire = await measure_wire(adapter, dsn, schema, lambda a: a.point_lookup_guests(ids))
    out: dict[str, Any] = {
        "work": work_d,
        "memory": mem_d,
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
    prep_wire = await measure_wire(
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

    native = await maybe_measure_native(adapter, "identity_map_read", cfg)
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
        mem = await measure_memory(op, verify=verify, rows=expected_len)
        work_d, mem_d = work.to_dict(), mem.to_dict()
    wire = await measure_wire(adapter, dsn, schema, lambda a: a.repeated_pk_service_reads(ids))
    return {
        "work": work_d,
        "memory": mem_d,
        "wire": wire.to_dict(),
    }


TRADEOFF_SCENARIO_NAMES: tuple[str, ...] = (
    "point_lookup",
    "identity_map_read",
    *WORKFLOW_SCENARIO_NAMES,
)
TRADEOFF_RUNNERS = {
    "point_lookup": run_point_lookup,
    "identity_map_read": run_identity_map_read,
    **WORKFLOW_RUNNERS,
}
