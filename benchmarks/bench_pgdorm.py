"""Standalone PostgreSQL 18 performance benchmark for pgdorm.

Measures:
  1. 10-statement 1-RTT Wavefront pipeline vs 10 sequential round-trips
  2. Bulk write: `insert_many` (`UNNEST`) vs `copy_from_arrow` (`COPY BINARY` from Polars)
  3. Bulk read: slotted OLTP `pool.all()` vs `pool.arrow()` vs `pool.copy_to_arrow()`

Run with:
    uv run --no-sync python benchmarks/bench_pgdorm.py --rows 10000
"""

import argparse
import asyncio
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

import polars as pl
from pydantic import TypeAdapter
from testcontainers.community.postgres import PostgresContainer

import pgdorm as pg
from pgdorm import Col


class BenchEvent(pg.Table):
    bench_event_id: Col[int] = pg.pk(default=pg.identity())
    category: Col[str] = pg.col()
    code: Col[pg.Int4] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
    recorded_at: Col[datetime] = pg.col()


async def run_benchmarks(dsn: str, rows: int) -> None:
    pool = await pg.Pool.connect(dsn, max_size=4)
    try:
        await pool.execute_raw(t"DROP TABLE IF EXISTS {BenchEvent}")
        await pool.create_all(BenchEvent)
        ts = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

        # 1. Pipeline (1 RTT) vs Sequential (10 RTTs)
        n_ops = 10
        t0 = time.perf_counter()
        async with pool.trace() as tr_seq:
            for i in range(n_ops):
                await pool.one(
                    pg.insert(BenchEvent)
                    .values(
                        BenchEvent(category="seq", code=i, amount=Decimal("1.00"), recorded_at=ts)
                    )
                    .returning(BenchEvent)
                )
        seq_ms = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        async with (
            pool.trace() as tr_pipe,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            for i in range(n_ops):
                pipe.add(
                    pg.insert(BenchEvent)
                    .values(
                        BenchEvent(category="pipe", code=i, amount=Decimal("1.00"), recorded_at=ts)
                    )
                    .returning(BenchEvent)
                )
        pipe_ms = (time.perf_counter() - t0) * 1000

        # 2. Bulk Write: UNNEST vs COPY BINARY (Polars -> Arrow C Stream -> PG)
        await pool.execute_raw(t"TRUNCATE {BenchEvent}")
        models = [
            BenchEvent(
                category=f"cat_{i % 16}",
                code=i,
                amount=Decimal(f"{i % 1000}.25"),
                recorded_at=ts,
            )
            for i in range(rows)
        ]
        t0 = time.perf_counter()
        await pool.execute(pg.insert_many(BenchEvent, models))
        unnest_ms = (time.perf_counter() - t0) * 1000

        await pool.execute_raw(t"TRUNCATE {BenchEvent}")
        df_in = pl.DataFrame(
            {
                "category": [f"cat_{i % 16}" for i in range(rows)],
                "code": pl.Series(list(range(rows)), dtype=pl.Int32),
                "amount": pl.Series(
                    [Decimal(f"{i % 1000}.25") for i in range(rows)],
                    dtype=pl.Decimal(12, 2),
                ),
                "recorded_at": pl.Series([ts] * rows, dtype=pl.Datetime("us", "UTC")),
            }
        )
        t0 = time.perf_counter()
        copied = await pool.copy_from_arrow(BenchEvent, df_in)
        copy_in_ms = (time.perf_counter() - t0) * 1000
        assert copied == rows

        # 3. Bulk Read: OLTP slots vs OLTP+Pydantic JSON vs Zero-hydration Rust JSON vs Arrow
        q_all = pg.select(BenchEvent)
        ta_events = TypeAdapter(list[BenchEvent])

        t0 = time.perf_counter()
        loaded_models = await pool.all(q_all)
        oltp_read_ms = (time.perf_counter() - t0) * 1000
        assert len(loaded_models) == rows

        t0 = time.perf_counter()
        pyd_json = ta_events.dump_json(await pool.all(q_all))
        oltp_pyd_json_ms = (time.perf_counter() - t0) * 1000
        assert pyd_json.startswith(b"[")

        t0 = time.perf_counter()
        rust_json = await pool.json(q_all)
        rust_json_ms = (time.perf_counter() - t0) * 1000
        assert rust_json.startswith(b"[")

        t0 = time.perf_counter()
        df_arrow = pl.DataFrame(await pool.arrow(q_all))
        arrow_read_ms = (time.perf_counter() - t0) * 1000
        assert df_arrow.height == rows

        t0 = time.perf_counter()
        df_copy = pl.DataFrame(await pool.copy_to_arrow(BenchEvent))
        copy_out_ms = (time.perf_counter() - t0) * 1000
        assert df_copy.height == rows

        stats = pool.stats()
        print(f"── pgdorm Benchmark ({rows:,} rows, PostgreSQL 18) ──")
        print(f"  10 inserts sequential : {seq_ms:7.2f} ms ({tr_seq.rtts} RTTs)")
        print(
            f"  10 inserts pipelined  : {pipe_ms:7.2f} ms ({tr_pipe.rtts} RTT) "
            f"[{seq_ms / max(pipe_ms, 0.01):.1f}x faster]"
        )
        print(
            f"  Bulk write UNNEST     : {unnest_ms:7.2f} ms "
            f"({rows / (unnest_ms / 1000):,.0f} rows/s)"
        )
        print(
            f"  Bulk write COPY BIN   : {copy_in_ms:7.2f} ms "
            f"({rows / (copy_in_ms / 1000):,.0f} rows/s)"
        )
        print(
            f"  Bulk read OLTP slots  : {oltp_read_ms:7.2f} ms "
            f"({rows / (oltp_read_ms / 1000):,.0f} rows/s)"
        )
        print(
            f"  Bulk read OLTP->PydJS : {oltp_pyd_json_ms:7.2f} ms "
            f"({rows / (oltp_pyd_json_ms / 1000):,.0f} rows/s)"
        )
        print(
            f"  Bulk read Rust JSON   : {rust_json_ms:7.2f} ms "
            f"({rows / (rust_json_ms / 1000):,.0f} rows/s) "
            f"[{oltp_pyd_json_ms / max(rust_json_ms, 0.01):.1f}x faster vs OLTP+Pyd]"
        )
        print(
            f"  Bulk read Arrow wire  : {arrow_read_ms:7.2f} ms "
            f"({rows / (arrow_read_ms / 1000):,.0f} rows/s)"
        )
        print(
            f"  Bulk read COPY BIN    : {copy_out_ms:7.2f} ms "
            f"({rows / (copy_out_ms / 1000):,.0f} rows/s)"
        )
        print(
            f"  PoolStats             : {stats.queries_executed} queries, "
            f"{stats.rtts_total} RTTs, hit ratio={stats.prepared_hit_ratio:.0%}"
        )
    finally:
        await pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run pgdorm live PostgreSQL 18 benchmarks.")
    parser.add_argument("--rows", type=int, default=10_000, help="Row count for bulk benchmarks.")
    parser.add_argument("--dsn", type=str, default=None, help="Optional existing PostgreSQL DSN.")
    args = parser.parse_args()

    if args.dsn:
        asyncio.run(run_benchmarks(args.dsn, args.rows))
        return

    with PostgresContainer(
        image="postgres:18-alpine",
        username="postgres",
        password="pgdorm_bench_password",
        dbname="pgdorm",
        driver=None,
    ) as pg_ctr:
        dsn = (
            f"postgresql://postgres:pgdorm_bench_password@"
            f"{pg_ctr.get_container_host_ip()}:{pg_ctr.get_exposed_port(5432)}/pgdorm"
        )
        asyncio.run(run_benchmarks(dsn, args.rows))


if __name__ == "__main__":
    main()
