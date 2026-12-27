"""Isolated per-ORM subprocess worker for clean CPU, memory, and wire-RTT measurement."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlparse

import typer

from bench.adapters import load_adapter
from bench.base import (
    OrmAdapter,
    verify_json_payload,
    verify_merge_deltas,
    verify_nested_json_payload,
)
from bench.dataset import (
    SCALES,
    ScaleConfig,
    make_bookings_and_charges,
    make_checkout_payload,
    make_events,
    make_feed_dataset,
    make_tenant_items,
)
from bench.metrics import WorkStats, ensure_release_pgdorm, measure_memory, measure_work
from bench.proxy import PgWireProxy, WireStats, normalize_sql_shape, rewrite_dsn_for_proxy
from bench.server_counters import ServerInstructionReader, ServerProbes, ServerTimeReader
from bench.worker_pg_native import PG_NATIVE_RUNNERS, PG_NATIVE_SCENARIO_NAMES
from bench.worker_stay import run_deep_join_graph
from bench.worker_tradeoffs import (
    TRADEOFF_RUNNERS,
    TRADEOFF_SCENARIO_NAMES,
)
from bench.worker_workflows import maybe_measure_native

ALL_SCENARIOS: tuple[str, ...] = (
    "pipeline_tx",
    "bulk_insert",
    "bulk_read_oltp",
    "api_json",
    "split_load",
    "staging_merge",
    "rls_tenant_query",
    "nested_json_api",
    "deep_join_graph",
    *TRADEOFF_SCENARIO_NAMES,
    *PG_NATIVE_SCENARIO_NAMES,
)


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
    proxy_dsn = rewrite_dsn_for_proxy(dsn, proxy_port)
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


async def _measure_pair(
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
    work = await _measure(op, probes, cfg, before_each=before_each, verify=verify)
    mem = await measure_memory(op, before_each=before_each, verify=verify, rows=rows)
    return work.to_dict(), mem.to_dict()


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
    work_d, mem_d = await _measure_pair(
        adapter, "pipeline_tx", op, probes, cfg, rows=4, verify=verify
    )

    async def wire_run(a: OrmAdapter) -> None:
        nonlocal seq
        seq += 1
        b, chs = make_checkout_payload(seq)
        verify(await a.tx_checkout(b, chs))

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    result: dict[str, Any] = {
        "work": work_d,
        "memory": mem_d,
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

    work_d, mem_d = await _measure_pair(
        adapter,
        "bulk_insert",
        op,
        probes,
        cfg,
        rows=cfg.oltp_rows,
        before_each=adapter.clear_events,
        verify=verify,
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
    proxy_dsn = rewrite_dsn_for_proxy(dsn, proxy_port)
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
            normalize_sql_shape(sql)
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
            normalize_sql_shape(sql)
            for sql in in_snap.sql_statements
            if "SELECT" in sql.upper() and "DOOR_EVENT" in sql.upper()
        }
    finally:
        await adapter.close()
        await proxy.close()
        await adapter.connect(dsn, schema)

    return {
        "work": work_d,
        "memory": mem_d,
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

    work_d, mem_d = await _measure_pair(
        adapter,
        "bulk_read_oltp",
        adapter.bulk_read_events,
        probes,
        cfg,
        rows=cfg.oltp_rows,
        verify=verify,
    )

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.bulk_read_events())

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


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

    work_d, mem_d = await _measure_pair(
        adapter, "api_json", op, probes, cfg, rows=cfg.json_rows, verify=verify
    )

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.api_json_events(cfg.json_rows))

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    result: dict[str, Any] = {
        "work": work_d,
        "memory": mem_d,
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

    work_d, mem_d = await _measure_pair(
        adapter,
        "split_load",
        adapter.load_bookings_with_charges,
        probes,
        cfg,
        rows=expected_total_rows,
        verify=verify,
    )

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.load_bookings_with_charges())

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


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

    work_d, mem_d = await _measure_pair(
        adapter,
        "staging_merge",
        op,
        probes,
        cfg,
        rows=len(feed),
        before_each=reset_feed,
        verify=verify,
    )

    async def wire_setup(a: OrmAdapter) -> None:
        await a.clear_feed_items()
        await a.seed_feed_items(seed)

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.merge_feed_items(feed))

    wire = await _wire_audit(adapter, dsn, schema, wire_setup, wire_run)
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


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

    work_d, mem_d = await _measure_pair(
        adapter,
        "rls_tenant_query",
        op,
        probes,
        cfg,
        rows=cfg.rls_rows_per_tenant,
        verify=verify,
    )

    async def wire_run(a: OrmAdapter) -> None:
        nonlocal seq
        t = seq % cfg.rls_tenants
        seq += 1
        verify(await a.rls_tenant_request(f"TEN-{t:03d}", f"T{t:03d}-ITEM-000", delta))

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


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

    work_d, mem_d = await _measure_pair(
        adapter,
        "nested_json_api",
        adapter.nested_json_bookings,
        probes,
        cfg,
        rows=expected_total_rows,
        verify=verify,
    )

    async def wire_run(a: OrmAdapter) -> None:
        verify(await a.nested_json_bookings())

    wire = await _wire_audit(adapter, dsn, schema, None, wire_run)
    return {"work": work_d, "memory": mem_d, "wire": wire.to_dict()}


SCENARIO_RUNNERS = {
    "pipeline_tx": _run_pipeline_tx,
    "bulk_insert": _run_bulk_insert,
    "bulk_read_oltp": _run_bulk_read_oltp,
    "api_json": _run_api_json,
    "split_load": _run_split_load,
    "staging_merge": _run_staging_merge,
    "rls_tenant_query": _run_rls_tenant_query,
    "nested_json_api": _run_nested_json_api,
    "deep_join_graph": run_deep_join_graph,
    **TRADEOFF_RUNNERS,
    **PG_NATIVE_RUNNERS,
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
        shutdown_fn = getattr(adapter, "shutdown", None)
        if callable(shutdown_fn):
            await cast(Callable[[], Awaitable[None]], shutdown_fn)()


_APP = typer.Typer(
    name="python -m bench.worker",
    help="Isolated per-ORM benchmark worker.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    *,
    adapter: Annotated[str, typer.Option("--adapter", help="ORM adapter slug.")],
    dsn: Annotated[str, typer.Option("--dsn", help="PostgreSQL DSN.")],
    scenarios: Annotated[str, typer.Option("--scenarios", help="Comma-separated scenario slugs.")],
    out: Annotated[Path, typer.Option("--out", help="Output JSON path for this worker.")],
    scale: Annotated[
        Literal["quick", "full"], typer.Option("--scale", help="Dataset scale.")
    ] = "full",
    repeats: Annotated[int | None, typer.Option("--repeats", help="Override repeat count.")] = None,
    warmup: Annotated[int | None, typer.Option("--warmup", help="Override warmup count.")] = None,
    allow_debug: Annotated[
        bool, typer.Option("--allow-debug", help="No-op compatibility flag for pure-Python pgdorm.")
    ] = False,
) -> None:
    if adapter == "pgdorm":
        ensure_release_pgdorm(allow_debug=allow_debug)
    scenario_list = [s.strip() for s in scenarios.split(",") if s.strip()]
    coro = run_worker(adapter, dsn, scale, scenario_list, repeats, warmup)
    out.write_text(json.dumps(asyncio.run(coro), indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(_APP)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=_APP.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
