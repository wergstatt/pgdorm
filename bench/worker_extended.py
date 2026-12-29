"""Extended profiler benchmark runners: bulk_update, keyset_pagination, and rich_types_codec."""

from collections.abc import Sequence
from typing import Any

from bench.base import OrmAdapter, verify_audit_envelopes, verify_keyset_page_ids
from bench.dataset import (
    ScaleConfig,
    make_audit_envelopes,
    make_events,
    make_feed_dataset,
    make_feed_updates,
)
from bench.metrics import measure_memory, measure_work
from bench.server_counters import ServerProbes
from bench.worker_pg_native import _run_pair, _wire_with_setup
from bench.worker_stream_topn import EverydaySpec, measure_everyday_variant

EXTENDED_SCENARIO_NAMES: tuple[str, ...] = (
    "bulk_update",
    "keyset_pagination",
    "rich_types_codec",
)


async def run_bulk_update(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    await adapter.clear_feed_items()
    seed, _, _ = make_feed_dataset(cfg.bulk_update_rows, 0, 0)
    await adapter.seed_feed_items(seed)
    ids = await adapter.list_feed_item_ids()
    updates = make_feed_updates(ids)

    async def op() -> int:
        return await adapter.bulk_update_feed_items(updates)

    def verify(count: int) -> None:
        assert count == len(updates), f"updated {count}, expected {len(updates)}"

    work_d, mem_d = await _run_pair(
        adapter, "bulk_update", op, probes, cfg, rows=len(updates), verify=verify
    )

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.bulk_update_feed_items(updates))

    wire = await _wire_with_setup(adapter, dsn, schema, None, wire_run)
    result: dict[str, Any] = {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}
    ev = await measure_everyday_variant(
        adapter,
        dsn,
        schema,
        cfg,
        probes,
        EverydaySpec(
            scenario="bulk_update",
            op=lambda: adapter.bulk_update_feed_items_everyday(updates),
            wire_run=lambda a: a.bulk_update_feed_items_everyday(updates),
            verify=verify,
            rows=len(updates),
            wire_audit=_wire_with_setup,
        ),
    )
    if ev is not None:
        result["everyday_variant"] = ev
    return result


async def run_keyset_pagination(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    await adapter.clear_events()
    await adapter.bulk_insert_events(make_events(cfg.oltp_rows))
    expected_total = cfg.keyset_pages * cfg.keyset_page_size

    async def op() -> list[int]:
        return await adapter.keyset_paginate_events(cfg.keyset_pages, cfg.keyset_page_size)

    def verify(ids: list[int]) -> None:
        verify_keyset_page_ids(ids, expected_total)

    work_d, mem_d = await _run_pair(
        adapter, "keyset_pagination", op, probes, cfg, rows=expected_total, verify=verify
    )

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.keyset_paginate_events(cfg.keyset_pages, cfg.keyset_page_size))

    wire = await _wire_with_setup(adapter, dsn, schema, None, wire_run)
    result: dict[str, Any] = {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}

    if (
        type(adapter).keyset_paginate_events_prepared
        is not OrmAdapter.keyset_paginate_events_prepared
    ):

        async def op_prep() -> list[int]:
            return await adapter.keyset_paginate_events_prepared(
                cfg.keyset_pages, cfg.keyset_page_size
            )

        work_p = await measure_work(
            op_prep,
            verify=verify,
            read_server_ms=probes.read_ms,
            read_server_instr=probes.read_instr,
            warmup=cfg.warmup,
            repeats=cfg.repeats,
        )
        mem_p = await measure_memory(op_prep, verify=verify, rows=expected_total)

        async def wire_run_p(a: OrmAdapter) -> None:
            verify(await a.keyset_paginate_events_prepared(cfg.keyset_pages, cfg.keyset_page_size))

        wire_p = await _wire_with_setup(adapter, dsn, schema, None, wire_run_p)
        result["prepared_variant"] = {
            "work": work_p.to_dict(),
            "memory": mem_p.to_dict(),
            "wire": wire_p.to_dict(),
        }

    return result


async def run_rich_types_codec(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    envelopes, expected_filtered = make_audit_envelopes(cfg.rich_rows)

    async def before_each() -> None:
        await adapter.clear_audit_envelopes()

    async def op() -> Sequence[Any]:
        return await adapter.rich_types_roundtrip(envelopes)

    def verify(rows: Sequence[Any]) -> None:
        verify_audit_envelopes(rows, expected_filtered)

    work_d, mem_d = await _run_pair(
        adapter,
        "rich_types_codec",
        op,
        probes,
        cfg,
        rows=cfg.rich_rows + expected_filtered,
        before_each=before_each,
        verify=verify,
    )

    async def wire_setup(a: OrmAdapter) -> None:
        await a.clear_audit_envelopes()

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.rich_types_roundtrip(envelopes))

    wire = await _wire_with_setup(adapter, dsn, schema, wire_setup, wire_run)
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


EXTENDED_RUNNERS = {
    "bulk_update": run_bulk_update,
    "keyset_pagination": run_keyset_pagination,
    "rich_types_codec": run_rich_types_codec,
}
