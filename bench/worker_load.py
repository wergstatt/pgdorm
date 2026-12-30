"""Subprocess worker runners for concurrent real-latency load workloads."""

import asyncio
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from bench.base import OrmAdapter, verify_dashboard_summary
from bench.dataset import (
    EVERYDAY_DOCS,
    DashboardSeeds,
    DashboardSummary,
    ScaleConfig,
    make_events,
    make_feed_dataset,
)
from bench.load import LoadConfig, LoadStats, measure_async_load, measure_threaded_load
from bench.proxy import rewrite_dsn_for_proxy
from bench.proxy_proc import SubprocessPgWireProxy, measure_ping_ms
from bench.stay_graph import make_stay_graph_dataset

LOAD_SCENARIO_NAMES: tuple[str, ...] = (
    "contended_booking",
    "dashboard_queries",
)

_STOCK_INITIAL_FREE = 1_000_000
_STOCK_PRICE = Decimal("120.00")


async def _run_contended_pass(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: LoadConfig,
    *,
    everyday: bool = False,
    shared_proxy: tuple[SubprocessPgWireProxy, str, float] | None = None,
) -> dict[str, Any]:
    if shared_proxy is not None:
        proxy, proxy_dsn, ping_ms = shared_proxy
        owns_proxy = False
    else:
        parsed = urlparse(dsn)
        proxy = SubprocessPgWireProxy(
            parsed.hostname or "127.0.0.1",
            parsed.port or 5432,
            one_way_delay_ms=cfg.rtt_delay_ms / 2.0,
        )
        proxy_port = await proxy.start()
        proxy_dsn = rewrite_dsn_for_proxy(dsn, proxy_port)
        ping_ms = await asyncio.to_thread(measure_ping_ms, proxy_dsn)
        owns_proxy = True
    await adapter.close()
    try:
        await adapter.connect(proxy_dsn, schema, max_size=cfg.pool_size)
        stock_id_holder = [await adapter.seed_room_stock(_STOCK_INITIAL_FREE, _STOCK_PRICE)]

        async def _reset_stock_before_window() -> None:
            stock_id_holder[0] = await adapter.seed_room_stock(_STOCK_INITIAL_FREE, _STOCK_PRICE)

        def _verify_bid(bid: int) -> None:
            assert bid > 0, f"expected positive booking_id, got {bid}"

        if adapter.sync_orm:
            sync_fn = (
                adapter.contended_book_one_everyday_sync
                if everyday
                else adapter.contended_book_one_sync
            )
            stats = await measure_threaded_load(
                lambda seq: sync_fn(stock_id_holder[0], seq),
                cfg=cfg,
                reset_proxy=proxy.reset,
                snapshot_proxy=proxy.snapshot,
                measured_ping_ms=ping_ms,
                verify=_verify_bid,
                on_before_window=_reset_stock_before_window,
                thread_cleanup=adapter.thread_cleanup,
            )
        else:
            async_fn = (
                adapter.contended_book_one_everyday if everyday else adapter.contended_book_one
            )
            stats = await measure_async_load(
                lambda seq: async_fn(stock_id_holder[0], seq),
                cfg=cfg,
                reset_proxy=proxy.reset,
                snapshot_proxy=proxy.snapshot,
                measured_ping_ms=ping_ms,
                verify=_verify_bid,
                on_before_window=_reset_stock_before_window,
            )

        free_after, bk_count, ch_count = await adapter.read_room_stock_audit(stock_id_holder[0])
        expected_free = _STOCK_INITIAL_FREE - stats.ops
        if free_after != expected_free or bk_count != stats.ops or ch_count != 3 * stats.ops:
            raise AssertionError(
                f"contended_booking lost update or charge mismatch: ops={stats.ops}, "
                f"free_after={free_after} (expected {expected_free}), "
                f"bookings={bk_count}, charges={ch_count}"
            )
        out = stats.to_dict()
        out["lock_held_rtts"] = max(1, round(stats.rtts_per_op) - 1)
        return out
    finally:
        await adapter.close()
        if owns_proxy:
            await proxy.close()
        await adapter.connect(dsn, schema)


async def run_contended_booking(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
) -> dict[str, Any]:
    load_0ms = await _run_contended_pass(
        adapter,
        dsn,
        schema,
        LoadConfig(
            clients=cfg.contended_clients,
            pool_size=cfg.contended_pool,
            duration_s=cfg.load_duration_s,
            warmup_s=cfg.load_warmup_s,
            rtt_delay_ms=0.0,
        ),
    )
    parsed = urlparse(dsn)
    proxy_1ms = SubprocessPgWireProxy(
        parsed.hostname or "127.0.0.1",
        parsed.port or 5432,
        one_way_delay_ms=0.5,
    )
    port_1ms = await proxy_1ms.start()
    dsn_1ms = rewrite_dsn_for_proxy(dsn, port_1ms)
    ping_1ms = await asyncio.to_thread(measure_ping_ms, dsn_1ms)
    shared_1ms = (proxy_1ms, dsn_1ms, ping_1ms)
    try:
        load_1ms = await _run_contended_pass(
            adapter,
            dsn,
            schema,
            LoadConfig(
                clients=cfg.contended_clients,
                pool_size=cfg.contended_pool,
                duration_s=cfg.load_duration_s,
                warmup_s=cfg.load_warmup_s,
                rtt_delay_ms=1.0,
            ),
            shared_proxy=shared_1ms,
        )
        result: dict[str, Any] = {
            "kind": "load",
            "wire": {"rtts": round(load_0ms["rtts_per_op"])},
            "load": {
                "delay_0ms": load_0ms,
                "delay_1ms": load_1ms,
            },
        }

        # Optional everyday variant at 1 ms real delay for SQLAlchemy 2 & Django ORM.
        try:
            ev_1ms = await _run_contended_pass(
                adapter,
                dsn,
                schema,
                LoadConfig(
                    clients=cfg.contended_clients,
                    pool_size=cfg.contended_pool,
                    duration_s=cfg.load_duration_s,
                    warmup_s=cfg.load_warmup_s,
                    rtt_delay_ms=1.0,
                ),
                everyday=True,
                shared_proxy=shared_1ms,
            )
        except NotImplementedError:
            return result
    finally:
        await proxy_1ms.close()
    meta = EVERYDAY_DOCS.get((adapter.name, "contended_booking"), {})
    result["everyday_variant"] = {
        "wire": {"rtts": round(ev_1ms["rtts_per_op"])},
        "load": {"delay_1ms": ev_1ms},
        **meta,
    }
    return result


async def _measure_dashboard_column(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    seeds: DashboardSeeds,
    expected: DashboardSummary,
    cfg: LoadConfig,
    *,
    strategy: str,
    shared_proxy: tuple[SubprocessPgWireProxy, str, float],
) -> dict[str, Any]:
    proxy, proxy_dsn, ping_ms = shared_proxy
    await adapter.close()
    try:
        await adapter.connect(proxy_dsn, schema, max_size=cfg.pool_size)

        def _verify(res: DashboardSummary) -> None:
            verify_dashboard_summary(res, expected)

        stats: LoadStats
        if adapter.sync_orm:
            stats = await measure_threaded_load(
                lambda _seq: adapter.dashboard_queries_seq_sync(seeds),
                cfg=cfg,
                reset_proxy=proxy.reset,
                snapshot_proxy=proxy.snapshot,
                measured_ping_ms=ping_ms,
                verify=_verify,
                thread_cleanup=adapter.thread_cleanup,
            )
        elif strategy == "gather":
            stats = await measure_async_load(
                lambda _seq: adapter.dashboard_queries_gather(seeds),
                cfg=cfg,
                reset_proxy=proxy.reset,
                snapshot_proxy=proxy.snapshot,
                measured_ping_ms=ping_ms,
                verify=_verify,
            )
        else:
            stats = await measure_async_load(
                lambda _seq: adapter.dashboard_queries_seq(seeds),
                cfg=cfg,
                reset_proxy=proxy.reset,
                snapshot_proxy=proxy.snapshot,
                measured_ping_ms=ping_ms,
                verify=_verify,
            )
        out = stats.to_dict()
        out["strategy"] = strategy
        return out
    finally:
        await adapter.close()
        await adapter.connect(dsn, schema)


async def _pick_best_dashboard_col(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    seeds: DashboardSeeds,
    expected: DashboardSummary,
    cfg: LoadConfig,
    *,
    has_gather: bool,
    shared_proxy: tuple[SubprocessPgWireProxy, str, float],
) -> dict[str, Any]:
    primary_strategy = (
        "pipeline" if adapter.name == "pgdorm" else ("threaded_seq" if adapter.sync_orm else "seq")
    )
    seq_res = await _measure_dashboard_column(
        adapter,
        dsn,
        schema,
        seeds,
        expected,
        cfg,
        strategy=primary_strategy,
        shared_proxy=shared_proxy,
    )
    if not has_gather:
        return seq_res
    gather_res = await _measure_dashboard_column(
        adapter,
        dsn,
        schema,
        seeds,
        expected,
        cfg,
        strategy="gather",
        shared_proxy=shared_proxy,
    )
    best = gather_res if gather_res["ops_per_sec"] > seq_res["ops_per_sec"] else seq_res
    best = dict(best)
    best["alternatives"] = {"seq": seq_res, "gather": gather_res}
    return best


async def run_dashboard_queries(
    adapter: OrmAdapter,
    dsn: str,
    schema: str,
    cfg: ScaleConfig,
) -> dict[str, Any]:
    # Seed stay graph, door events, and feed items so all 8 indexed queries hit real data.
    dataset = make_stay_graph_dataset(
        n_regions=cfg.stay_regions,
        n_dorms=cfg.stay_dorms,
        n_rooms=cfg.stay_rooms,
        n_guests=cfg.stay_guests,
        n_bookings=cfg.stay_bookings,
        charges_per_booking=cfg.stay_charges_per_booking,
        payments_per_booking=cfg.stay_payments_per_booking,
    )
    await adapter.clear_booking_companions()
    await adapter.clear_stay_graph()
    await adapter.seed_stay_graph(dataset)
    await adapter.clear_events()
    await adapter.bulk_insert_events(make_events(200))
    await adapter.clear_feed_items()
    seed_feed, _, _ = make_feed_dataset(50, 0, 0)
    await adapter.seed_feed_items(seed_feed)

    seeds = await adapter.get_dashboard_seeds()
    expected = (
        adapter.dashboard_queries_seq_sync(seeds)
        if adapter.sync_orm
        else await adapter.dashboard_queries_seq(seeds)
    )
    assert expected.guest_name and expected.recent_bookings > 0
    assert expected.charge_count > 0 and expected.payment_count > 0
    assert expected.room_number and expected.dorm_region
    assert expected.recent_events == 5 and expected.feed_rate > Decimal(0)

    has_gather = False
    if not adapter.sync_orm and adapter.name != "pgdorm":
        try:
            g_res = await adapter.dashboard_queries_gather(seeds)
            verify_dashboard_summary(g_res, expected)
            has_gather = True
        except NotImplementedError:
            has_gather = False

    parsed = urlparse(dsn)
    proxy_1ms = SubprocessPgWireProxy(
        parsed.hostname or "127.0.0.1",
        parsed.port or 5432,
        one_way_delay_ms=0.5,
    )
    port_1ms = await proxy_1ms.start()
    dsn_1ms = rewrite_dsn_for_proxy(dsn, port_1ms)
    ping_1ms = await asyncio.to_thread(measure_ping_ms, dsn_1ms)
    shared_1ms = (proxy_1ms, dsn_1ms, ping_1ms)
    try:
        c1 = await _pick_best_dashboard_col(
            adapter,
            dsn,
            schema,
            seeds,
            expected,
            LoadConfig(
                clients=1,
                pool_size=cfg.dashboard_pool,
                duration_s=cfg.load_duration_s,
                warmup_s=cfg.load_warmup_s,
                rtt_delay_ms=1.0,
            ),
            has_gather=has_gather,
            shared_proxy=shared_1ms,
        )
        c_load = await _pick_best_dashboard_col(
            adapter,
            dsn,
            schema,
            seeds,
            expected,
            LoadConfig(
                clients=cfg.dashboard_clients,
                pool_size=cfg.dashboard_pool,
                duration_s=cfg.load_duration_s,
                warmup_s=cfg.load_warmup_s,
                rtt_delay_ms=1.0,
            ),
            has_gather=has_gather,
            shared_proxy=shared_1ms,
        )
    finally:
        await proxy_1ms.close()
    return {
        "kind": "load",
        "wire": {"rtts": round(c1["rtts_per_op"])},
        "load": {
            "single_client_1ms": c1,
            "loaded_1ms": c_load,
        },
    }
