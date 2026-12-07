"""Isolated per-ORM subprocess worker for clean CPU, memory, and wire-RTT measurement."""

import asyncio
import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from cyclopts import App, Parameter

from bench.adapters import load_adapter
from bench.base import (
    OrmAdapter,
    verify_json_payload,
    verify_merge_deltas,
    verify_nested_json_payload,
    verify_polars_df,
    verify_reverse_etl_rows,
)
from bench.dataset import (
    SCALES,
    ScaleConfig,
    make_bookings_and_charges,
    make_checkout_payload,
    make_events,
    make_events_df,
    make_feed_dataset,
    make_reverse_etl_expected,
    make_tenant_items,
)
from bench.metrics import WorkStats, ensure_release_pgdorm, measure_memory, measure_work
from bench.proxy import PgWireProxy, WireStats
from bench.server_counters import ServerInstructionReader, ServerProbes, ServerTimeReader
from bench.worker_stay import run_deep_join_graph
from bench.worker_tradeoffs import (
    TRADEOFF_RUNNERS,
    TRADEOFF_SCENARIO_NAMES,
    rewrite_dsn_for_proxy,
)

ALL_SCENARIOS: tuple[str, ...] = (
    "pipeline_tx",
    "bulk_insert",
    "bulk_read_oltp",
    "api_json",
    "split_load",
    "arrow_polars",
    "staging_merge",
    "rls_tenant_query",
    "nested_json_api",
    "reverse_etl_duckdb",
    "deep_join_graph",
    *TRADEOFF_SCENARIO_NAMES,
)

_rewrite_dsn_for_proxy = rewrite_dsn_for_proxy


def _normalize_sql_shape(sql: str) -> str:
    return " ".join(sql.split())


async def _measure(
    op: Any,
    probes: ServerProbes,
    cfg: ScaleConfig,
    *,
    before_each: Any = None,
    verify: Any = None,
) -> WorkStats:
    return await measure_work(
        op,
        before_each=before_each,
        verify=verify,
        read_server_ms=probes.read_ms,
        read_server_instr=probes.read_instr,
        warmup=cfg.warmup,
        repeats=cfg.repeats,
    )


async def _wire_audit(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    setup_fn: Any,
    run_fn: Any,
    *,
    capture_sql: bool = False,
) -> WireStats:
    """Temporarily route `adapter` through the wire proxy, warm up once, and measure 1 pass."""
    parsed = urlparse(dsn)
    proxy = PgWireProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    proxy_port = await proxy.start()
    proxy_dsn = _rewrite_dsn_for_proxy(dsn, proxy_port)
    await adapter.close()
    try:
        await adapter.connect(proxy_dsn, schema)
        # Warm up pool & prepared statement cache before counting wire RTTs.
        for _ in range(3):
            if setup_fn is not None:
                await setup_fn(adapter)
            await run_fn(adapter)

        if setup_fn is not None:
            await setup_fn(adapter)
        await asyncio.sleep(0.01)
        proxy.reset(capture_sql=capture_sql)
        await run_fn(adapter)
        await asyncio.sleep(0.01)
        return proxy.snapshot()
    finally:
        await adapter.close()
        await proxy.close()
        await adapter.connect(dsn, schema)


async def _run_pipeline_tx(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    seq = 0

    async def op() -> tuple[int, int]:
        nonlocal seq
        seq += 1
        booking, charges = make_checkout_payload(seq)
        return await adapter.tx_checkout(booking, charges)

    def verify(res: tuple[int, int]) -> None:
        bid, n_charges = res
        assert bid > 0 and n_charges == 3, f"bad checkout result: {res}"

    await adapter.clear_bookings()
    work = await _measure(op, probes, cfg, verify=verify)
    mem = await measure_memory(op, verify=verify, rows=4)

    async def wire_run(a: OrmAdapter) -> None:
        nonlocal seq
        seq += 1
        b, chs = make_checkout_payload(seq)
        verify(await a.tx_checkout(b, chs))

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    result: dict[str, Any] = {
        "work": work.to_dict(),
        "memory": mem.to_dict(),
        "wire": wire.to_dict(),
    }

    if adapter.name == "pgdorm":

        async def op_prep() -> tuple[int, int]:
            nonlocal seq
            seq += 1
            booking, charges = make_checkout_payload(seq)
            return await adapter.tx_checkout_prepared(booking, charges)

        work_p = await _measure(op_prep, probes, cfg, verify=verify)
        mem_p = await measure_memory(op_prep, verify=verify, rows=4)

        async def wire_run_p(a: OrmAdapter) -> None:
            nonlocal seq
            seq += 1
            b, chs = make_checkout_payload(seq)
            verify(await a.tx_checkout_prepared(b, chs))

        wire_p = await _wire_audit(adapter, dsn, schema, None, wire_run_p)
        result["prepared_variant"] = {
            "work": work_p.to_dict(),
            "memory": mem_p.to_dict(),
            "wire": wire_p.to_dict(),
        }

    return result


async def _run_bulk_insert(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    events = make_events(cfg.oltp_rows)

    async def op() -> int:
        return await adapter.bulk_insert_events(events)

    def verify(n: int) -> None:
        assert n == cfg.oltp_rows, f"inserted {n}, expected {cfg.oltp_rows}"

    work = await _measure(op, probes, cfg, before_each=adapter.clear_events, verify=verify)
    mem = await measure_memory(
        op, before_each=adapter.clear_events, verify=verify, rows=cfg.oltp_rows
    )

    async def wire_setup(a: OrmAdapter) -> None:
        await a.clear_events()

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.bulk_insert_events(events))

    wire = await _wire_audit(adapter, dsn, schema, wire_setup, wire_run)

    # Plan-hygiene audit across 5 distinct batch sizes & 5 distinct IN/ANY list sizes.
    parsed = urlparse(dsn)
    proxy = PgWireProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    proxy_port = await proxy.start()
    proxy_dsn = _rewrite_dsn_for_proxy(dsn, proxy_port)
    await adapter.close()
    try:
        await adapter.connect(proxy_dsn, schema)
        await adapter.clear_events()
        # Warm up connection on size=1 (outside batch_sizes) so all 5 varied sizes are audited.
        await adapter.bulk_insert_events(events[:1])
        await adapter.clear_events()

        await asyncio.sleep(0.01)
        proxy.reset(capture_sql=True)
        for sz in cfg.batch_sizes:
            await adapter.bulk_insert_events(events[:sz])
        await asyncio.sleep(0.01)
        ins_snap = proxy.snapshot()

        insert_shapes = {
            _normalize_sql_shape(sql)
            for sql in ins_snap.sql_statements
            if "INSERT" in sql.upper() and "DOOR_EVENT" in sql.upper()
        }

        # Seed full event table once, warm up size=1, then run 5 distinct list lengths.
        await adapter.clear_events()
        await adapter.bulk_insert_events(events)
        await adapter.in_lookup_events([0])

        await asyncio.sleep(0.01)
        proxy.reset(capture_sql=True)
        for sz in cfg.in_list_sizes:
            matched = await adapter.in_lookup_events(list(range(sz)))
            assert matched == sz, f"in_lookup matched {matched}, expected {sz}"
        await asyncio.sleep(0.01)
        in_snap = proxy.snapshot()

        in_shapes = {
            _normalize_sql_shape(sql)
            for sql in in_snap.sql_statements
            if "SELECT" in sql.upper() and "DOOR_EVENT" in sql.upper()
        }
    finally:
        await adapter.close()
        await proxy.close()
        await adapter.connect(dsn, schema)

    return {
        "work": work.to_dict(),
        "memory": mem.to_dict(),
        "wire": wire.to_dict(),
        "plan_hygiene": {
            "batch_sizes": list(cfg.batch_sizes),
            "insert_sql_shapes": max(1, len(insert_shapes)),
            "in_list_sizes": list(cfg.in_list_sizes),
            "in_sql_shapes": max(1, len(in_shapes)),
        },
    }


async def _run_bulk_read_oltp(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    await adapter.clear_events()
    await adapter.bulk_insert_events(make_events(cfg.oltp_rows))

    def verify(rows: Any) -> None:
        assert len(rows) == cfg.oltp_rows, f"read {len(rows)}, expected {cfg.oltp_rows}"

    work = await _measure(adapter.bulk_read_events, probes, cfg, verify=verify)
    mem = await measure_memory(adapter.bulk_read_events, verify=verify, rows=cfg.oltp_rows)

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.bulk_read_events())

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    return {"work": work.to_dict(), "memory": mem.to_dict(), "wire": wire.to_dict()}


async def _run_api_json(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    await adapter.clear_events()
    await adapter.bulk_insert_events(make_events(cfg.json_rows))

    async def op() -> bytes:
        return await adapter.api_json_events(cfg.json_rows)

    def verify(payload: bytes) -> None:
        verify_json_payload(payload, cfg.json_rows)

    work = await _measure(op, probes, cfg, verify=verify)
    mem = await measure_memory(op, verify=verify, rows=cfg.json_rows)

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.api_json_events(cfg.json_rows))

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    result: dict[str, Any] = {
        "work": work.to_dict(),
        "memory": mem.to_dict(),
        "wire": wire.to_dict(),
    }

    if adapter.name == "pgdorm":

        async def op_pyd() -> bytes:
            return await adapter.api_json_events_pydantic(cfg.json_rows)

        work_p = await _measure(op_pyd, probes, cfg, verify=verify)
        mem_p = await measure_memory(op_pyd, verify=verify, rows=cfg.json_rows)

        async def wire_run_p(a: OrmAdapter) -> None:
            verify(await a.api_json_events_pydantic(cfg.json_rows))

        wire_p = await _wire_audit(adapter, dsn, schema, None, wire_run_p)
        result["pydantic_variant"] = {
            "work": work_p.to_dict(),
            "memory": mem_p.to_dict(),
            "wire": wire_p.to_dict(),
        }

    if type(adapter).api_json_server is not OrmAdapter.api_json_server:

        async def op_srv() -> bytes:
            return await adapter.api_json_server(cfg.json_rows)

        work_s = await _measure(op_srv, probes, cfg, verify=verify)
        mem_s = await measure_memory(op_srv, verify=verify, rows=cfg.json_rows)

        async def wire_run_s(a: OrmAdapter) -> None:
            verify(await a.api_json_server(cfg.json_rows))

        wire_s = await _wire_audit(adapter, dsn, schema, None, wire_run_s)
        result["server_json_variant"] = {
            "work": work_s.to_dict(),
            "memory": mem_s.to_dict(),
            "wire": wire_s.to_dict(),
        }

    return result


async def _run_split_load(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    await adapter.clear_bookings()
    items = make_bookings_and_charges(cfg.split_parents, cfg.split_children_per_parent)
    await adapter.seed_bookings_with_charges(items)
    expected_total_rows = cfg.split_parents * (1 + cfg.split_children_per_parent)

    def verify(res: list[tuple[str, int]]) -> None:
        assert len(res) == cfg.split_parents, (
            f"got {len(res)} parents, expected {cfg.split_parents}"
        )
        for _, n_ch in res:
            assert n_ch == cfg.split_children_per_parent, (
                f"expected {cfg.split_children_per_parent} charges, got {n_ch}"
            )

    work = await _measure(adapter.load_bookings_with_charges, probes, cfg, verify=verify)
    mem = await measure_memory(
        adapter.load_bookings_with_charges, verify=verify, rows=expected_total_rows
    )

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.load_bookings_with_charges())

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    return {"work": work.to_dict(), "memory": mem.to_dict(), "wire": wire.to_dict()}


async def _run_arrow_polars(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    df_in = make_events_df(cfg.arrow_rows)

    async def op_ingest() -> int:
        return await adapter.ingest_events_from_polars(df_in)

    def verify_ingest(n: int) -> None:
        assert n == cfg.arrow_rows, f"ingested {n}, expected {cfg.arrow_rows}"

    ingest_work = await _measure(
        op_ingest, probes, cfg, before_each=adapter.clear_events, verify=verify_ingest
    )
    ingest_mem = await measure_memory(
        op_ingest, before_each=adapter.clear_events, verify=verify_ingest, rows=cfg.arrow_rows
    )

    async def wire_setup_in(a: OrmAdapter) -> None:
        await a.clear_events()

    async def wire_run_in(a: OrmAdapter) -> None:
        verify_ingest(await a.ingest_events_from_polars(df_in))

    ingest_wire = await _wire_audit(adapter, dsn, schema, wire_setup_in, wire_run_in)

    # Ensure exactly arrow_rows exist for export benchmark.
    await adapter.clear_events()
    verify_ingest(await adapter.ingest_events_from_polars(df_in))

    def verify_export(df: Any) -> None:
        verify_polars_df(df, cfg.arrow_rows)

    export_work = await _measure(adapter.export_events_to_polars, probes, cfg, verify=verify_export)
    export_mem = await measure_memory(
        adapter.export_events_to_polars, verify=verify_export, rows=cfg.arrow_rows
    )

    async def wire_run_out(a: OrmAdapter) -> None:
        verify_export(await a.export_events_to_polars())

    export_wire = await _wire_audit(adapter, dsn, schema, None, wire_run_out)
    return {
        "export": {
            "work": export_work.to_dict(),
            "memory": export_mem.to_dict(),
            "wire": export_wire.to_dict(),
        },
        "ingest": {
            "work": ingest_work.to_dict(),
            "memory": ingest_mem.to_dict(),
            "wire": ingest_wire.to_dict(),
        },
    }


async def _run_staging_merge(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    seed, feed, expected = make_feed_dataset(
        cfg.merge_initial, cfg.merge_updates, cfg.merge_inserts
    )

    async def reset_feed() -> None:
        await adapter.clear_feed_items()
        await adapter.seed_feed_items(seed)

    async def op() -> Any:
        return await adapter.merge_feed_items(feed)

    def verify(deltas: Any) -> None:
        verify_merge_deltas(deltas, expected)

    work = await _measure(op, probes, cfg, before_each=reset_feed, verify=verify)
    mem = await measure_memory(op, before_each=reset_feed, verify=verify, rows=len(feed))

    async def wire_setup(a: OrmAdapter) -> None:
        await a.clear_feed_items()
        await a.seed_feed_items(seed)

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.merge_feed_items(feed))

    wire = await _wire_audit(adapter, dsn, schema, wire_setup, wire_run)
    return {"work": work.to_dict(), "memory": mem.to_dict(), "wire": wire.to_dict()}


async def _run_rls_tenant_query(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    from decimal import Decimal

    items = make_tenant_items(cfg.rls_tenants, cfg.rls_rows_per_tenant)
    await adapter.clear_tenant_items()
    await adapter.seed_tenant_items(items)

    seq = 0
    delta = Decimal("5.00")

    async def op() -> tuple[int, Decimal]:
        nonlocal seq
        t = seq % cfg.rls_tenants
        seq += 1
        return await adapter.rls_tenant_request(f"TEN-{t:03d}", f"T{t:03d}-ITEM-000", delta)

    def verify(res: tuple[int, Decimal]) -> None:
        visible, updated_bal = res
        assert visible == cfg.rls_rows_per_tenant, (
            f"RLS isolation failed: saw {visible} rows, expected {cfg.rls_rows_per_tenant}"
        )
        assert updated_bal > Decimal("100.00"), f"unexpected RLS updated balance: {updated_bal}"

    work = await _measure(op, probes, cfg, verify=verify)
    mem = await measure_memory(op, verify=verify, rows=cfg.rls_rows_per_tenant)

    async def wire_run(a: OrmAdapter) -> None:
        nonlocal seq
        t = seq % cfg.rls_tenants
        seq += 1
        verify(await a.rls_tenant_request(f"TEN-{t:03d}", f"T{t:03d}-ITEM-000", delta))

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    return {"work": work.to_dict(), "memory": mem.to_dict(), "wire": wire.to_dict()}


async def _run_nested_json_api(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    await adapter.clear_bookings()
    items = make_bookings_and_charges(cfg.split_parents, cfg.split_children_per_parent)
    await adapter.seed_bookings_with_charges(items)
    expected_total_rows = cfg.split_parents * (1 + cfg.split_children_per_parent)

    def verify(payload: bytes) -> None:
        verify_nested_json_payload(payload, cfg.split_parents, cfg.split_children_per_parent)

    work = await _measure(adapter.nested_json_bookings, probes, cfg, verify=verify)
    mem = await measure_memory(
        adapter.nested_json_bookings, verify=verify, rows=expected_total_rows
    )

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.nested_json_bookings())

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    return {"work": work.to_dict(), "memory": mem.to_dict(), "wire": wire.to_dict()}


async def _run_reverse_etl_duckdb(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
    probes: ServerProbes,
) -> dict[str, Any]:
    await adapter.clear_events()
    await adapter.bulk_insert_events(make_events(cfg.reverse_etl_events))
    seed_rows, expected = make_reverse_etl_expected(
        cfg.reverse_etl_events, cfg.reverse_etl_buckets_per_cat
    )

    async def reset_summaries() -> None:
        await adapter.clear_summaries()
        await adapter.seed_summaries(seed_rows)

    async def op() -> Any:
        return await adapter.reverse_etl_duckdb(cfg.reverse_etl_buckets_per_cat)

    def verify(rows: Any) -> None:
        verify_reverse_etl_rows(rows, expected)

    work = await _measure(op, probes, cfg, before_each=reset_summaries, verify=verify)
    mem = await measure_memory(
        op, before_each=reset_summaries, verify=verify, rows=cfg.reverse_etl_events
    )

    async def wire_setup(a: OrmAdapter) -> None:
        await a.clear_summaries()
        await a.seed_summaries(seed_rows)

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.reverse_etl_duckdb(cfg.reverse_etl_buckets_per_cat))

    wire = await _wire_audit(adapter, dsn, schema, wire_setup, wire_run)
    return {"work": work.to_dict(), "memory": mem.to_dict(), "wire": wire.to_dict()}


SCENARIO_RUNNERS = {
    "pipeline_tx": _run_pipeline_tx,
    "bulk_insert": _run_bulk_insert,
    "bulk_read_oltp": _run_bulk_read_oltp,
    "api_json": _run_api_json,
    "split_load": _run_split_load,
    "arrow_polars": _run_arrow_polars,
    "staging_merge": _run_staging_merge,
    "rls_tenant_query": _run_rls_tenant_query,
    "nested_json_api": _run_nested_json_api,
    "reverse_etl_duckdb": _run_reverse_etl_duckdb,
    "deep_join_graph": run_deep_join_graph,
    **TRADEOFF_RUNNERS,
}


async def run_worker(
    adapter_name: str,
    dsn: str,
    scale_name: str,
    scenarios: list[str],
    repeats_override: int | None,
    warmup_override: int | None,
) -> dict[str, Any]:
    base_cfg = SCALES[scale_name]
    cfg = replace(
        base_cfg,
        warmup=warmup_override if warmup_override is not None else base_cfg.warmup,
        repeats=repeats_override if repeats_override is not None else base_cfg.repeats,
    )
    schema = f"bench_{adapter_name}"
    adapter = load_adapter(adapter_name)
    server_reader = ServerTimeReader(dsn)
    server_instr = ServerInstructionReader(dsn)
    probes = ServerProbes(
        read_ms=server_reader.read_ms,
        read_instr=server_instr.read_instructions,
    )
    await adapter.connect(dsn, schema)
    try:
        await adapter.setup_schema()
        results: dict[str, Any] = {}
        for scenario in scenarios:
            runner = SCENARIO_RUNNERS[scenario]
            results[scenario] = await runner(adapter, dsn, schema, cfg, probes)
        return {
            "name": adapter.name,
            "label": adapter.label,
            "driver": adapter.driver,
            "sync_orm": adapter.sync_orm,
            "version": adapter.version(),
            "scenarios": results,
        }
    finally:
        server_reader.close()
        await adapter.close()


_APP = App(
    name="python -m bench.worker",
    help="Isolated per-ORM benchmark worker.",
)


@_APP.default
def _run_cli(
    *,
    adapter: Annotated[str, Parameter(help="ORM adapter slug.")],
    dsn: Annotated[str, Parameter(help="PostgreSQL DSN.")],
    scenarios: Annotated[str, Parameter(help="Comma-separated scenario slugs.")],
    out: Annotated[Path, Parameter(help="Output JSON path for this worker.")],
    scale: Annotated[Literal["quick", "full"], Parameter(help="Dataset scale.")] = "full",
    repeats: Annotated[int | None, Parameter(help="Override repeat count.")] = None,
    warmup: Annotated[int | None, Parameter(help="Override warmup count.")] = None,
    allow_debug: Annotated[bool, Parameter(negative="", help="Allow debug _pgdorm build.")] = False,
) -> None:
    if adapter == "pgdorm":
        ensure_release_pgdorm(allow_debug=allow_debug)
    scenario_list = [s.strip() for s in scenarios.split(",") if s.strip()]
    coro = run_worker(adapter, dsn, scale, scenario_list, repeats, warmup)
    out.write_text(json.dumps(asyncio.run(coro), indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> None:
    _APP(list(argv) if argv is not None else None, result_action="return_value")


if __name__ == "__main__":
    main()
