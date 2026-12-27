"""Sustained PostgreSQL 19 connection-pool, memory, and prepared-cache soak runner."""

import asyncio
import gc
import sys
import time
import tracemalloc
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Protocol

import typer

import pgdorm as pgd
from pgdorm.testing import PG19_IMAGE, postgres_container

REPO_ROOT = Path(__file__).resolve().parent.parent
_EXAMPLES_DIR = str(REPO_ROOT / "examples")
if _EXAMPLES_DIR not in sys.path:
    sys.path.insert(0, _EXAMPLES_DIR)

from schema import Region  # noqa: E402


@dataclass(frozen=True, kw_only=True, slots=True)
class SoakResult:
    tx_count: int
    elapsed_s: float
    tx_per_sec: float
    heap_growth_bytes: int
    heap_peak_bytes: int
    connections_opened: int
    connections_closed: int
    connections_in_use: int
    connections_idle: int
    prepared_hits: int
    prepared_misses: int
    rtts_total: int


async def run_soak(
    dsn: str,
    *,
    tx_count: int,
    concurrency: int,
    pool_size: int,
    max_queries: int,
    max_heap_growth_mb: float,
) -> SoakResult:
    admin = await pgd.Pool.connect(dsn, max_size=2, pool_mode=pgd.enums.PoolMode.DIRECT)
    try:
        await admin.create_all(Region)
        codes = [f"SOAK-{i:03d}" for i in range(concurrency)]
        await admin.insert_many([Region(code=c, name=f"seed-{i}") for i, c in enumerate(codes)])
    finally:
        await admin.close()

    pool = await pgd.Pool.connect(
        dsn,
        max_size=pool_size,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(max_queries=max_queries),
    )
    try:
        sel_region = pgd.prepare(pgd.select(Region).where(Region.code == pgd.param("code", str)))

        async def _worker(worker_id: int, iterations: int, *, offset: int) -> None:
            code = codes[worker_id]
            for step in range(iterations):
                async with pool.transaction() as tx:
                    row = await tx.one(sel_region.bind(code=code))
                    if row.code != code:
                        raise AssertionError(f"Expected code={code!r}, got {row.code!r}")
                    updated = await tx.one(
                        pgd.update(Region)
                        .set(name=f"w{worker_id}-{offset + step}")
                        .where(Region.code == code)
                        .returning(Region.region_id, Region.name)
                    )
                    if updated[0] != row.region_id:
                        raise AssertionError("Updated region_id mismatch")

        # Warm up connections and prepared caches before heap measurement.
        await asyncio.gather(*(_worker(w, 8, offset=0) for w in range(concurrency)))

        tracemalloc.start()
        try:
            gc.collect()
            mem_before, _ = tracemalloc.get_traced_memory()
            t0 = time.monotonic()

            base, rem = divmod(tx_count, concurrency)
            await asyncio.gather(
                *(_worker(w, base + (1 if w < rem else 0), offset=100) for w in range(concurrency))
            )

            elapsed_s = max(time.monotonic() - t0, 1e-6)
            gc.collect()
            mem_after, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        stats = pool.stats()
        prep_srf = pgd.select_from_func(pgd.func("pg_prepared_statement"), alias="ps")
        server_prepared_count = len(await pool.all(prep_srf.columns(prep_srf.col("name", str))))
        result = SoakResult(
            tx_count=tx_count,
            elapsed_s=elapsed_s,
            tx_per_sec=tx_count / elapsed_s,
            heap_growth_bytes=mem_after - mem_before,
            heap_peak_bytes=peak,
            connections_opened=stats.connections_opened,
            connections_closed=stats.connections_closed,
            connections_in_use=stats.connections_in_use,
            connections_idle=stats.connections_idle,
            prepared_hits=stats.prepared_hits,
            prepared_misses=stats.prepared_misses,
            rtts_total=stats.rtts_total,
        )
        _assert_soak_bounds(
            result,
            total_txs=tx_count + concurrency * 8,
            pool_size=pool_size,
            server_prepared_count=server_prepared_count,
            max_heap_growth_mb=max_heap_growth_mb,
        )
        return result
    finally:
        await pool.close()


def _assert_soak_bounds(
    res: SoakResult,
    *,
    total_txs: int,
    pool_size: int,
    server_prepared_count: int,
    max_heap_growth_mb: float,
) -> None:
    if res.connections_in_use != 0:
        raise AssertionError(f"Leaked connections: connections_in_use={res.connections_in_use}")
    if res.connections_idle > pool_size:
        raise AssertionError(
            f"Idle connections {res.connections_idle} exceeded pool_size={pool_size}"
        )
    if res.connections_closed < 1:
        raise AssertionError("Expected connection churn (connections_closed >= 1)")
    min_hits = total_txs * 2 - res.connections_opened * 4
    if res.prepared_hits < min_hits:
        raise AssertionError(
            f"Prepared cache hit count {res.prepared_hits} below expected floor {min_hits}"
        )
    max_misses = total_txs * 2 + res.connections_opened * 8
    if res.prepared_misses > max_misses:
        raise AssertionError(
            f"Prepared statement misses {res.prepared_misses} exceeded bound {max_misses}"
        )
    if server_prepared_count > 8:
        raise AssertionError(
            f"Server-side pg_prepared_statements count {server_prepared_count} exceeded bound 8"
        )
    max_bytes = int(max_heap_growth_mb * 1024 * 1024)
    if res.heap_growth_bytes > max_bytes:
        raise AssertionError(f"Python heap growth {res.heap_growth_bytes} B exceeded {max_bytes} B")


class _PgContainerProto(Protocol):
    username: str
    password: str
    dbname: str

    def get_container_host_ip(self) -> str: ...
    def get_exposed_port(self, port: int) -> int | str: ...


def _container_dsn(ctr: _PgContainerProto) -> str:
    host = ctr.get_container_host_ip()
    port = int(ctr.get_exposed_port(5432))
    return f"postgresql://{ctr.username}:{ctr.password}@{host}:{port}/{ctr.dbname}"


_APP = typer.Typer(
    name="tools/soak.py",
    help=__doc__,
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    *,
    tx_count: Annotated[
        int,
        typer.Option("--tx-count", help="Total transactions to execute across concurrent workers."),
    ] = 10_000,
    concurrency: Annotated[
        int, typer.Option("--concurrency", help="Concurrent asyncio worker tasks.")
    ] = 16,
    pool_size: Annotated[
        int, typer.Option("--pool-size", help="Maximum connection pool size.")
    ] = 8,
    max_queries: Annotated[
        int,
        typer.Option(
            "--max-queries", help="Recycle each pooled connection after this many queries."
        ),
    ] = 500,
    max_heap_growth_mb: Annotated[
        float,
        typer.Option(
            "--max-heap-growth-mb", help="Maximum allowed tracemalloc Python heap growth in MiB."
        ),
    ] = 16.0,
    dsn: Annotated[
        str | None,
        typer.Option("--dsn", help="Optional existing PostgreSQL DSN (skips container startup)."),
    ] = None,
) -> None:
    if tx_count <= 0 or concurrency <= 0 or pool_size <= 0 or max_queries <= 0:
        print("Error: numeric soak parameters must be positive.", file=sys.stderr)
        raise typer.Exit(2)

    if dsn is not None:
        res = asyncio.run(
            run_soak(
                dsn,
                tx_count=tx_count,
                concurrency=concurrency,
                pool_size=pool_size,
                max_queries=max_queries,
                max_heap_growth_mb=max_heap_growth_mb,
            )
        )
    else:
        with postgres_container(image=PG19_IMAGE) as ctr:
            res = asyncio.run(
                run_soak(
                    _container_dsn(ctr),
                    tx_count=tx_count,
                    concurrency=concurrency,
                    pool_size=pool_size,
                    max_queries=max_queries,
                    max_heap_growth_mb=max_heap_growth_mb,
                )
            )

    print(
        f"SOAK PASS: {res.tx_count} txs in {res.elapsed_s:.2f}s ({res.tx_per_sec:.0f} tx/s) | "
        f"conns opened={res.connections_opened} closed={res.connections_closed} "
        f"in_use={res.connections_in_use} idle={res.connections_idle} | "
        f"prepared hits={res.prepared_hits} misses={res.prepared_misses} | "
        f"heap delta={res.heap_growth_bytes / 1024:.1f} KiB "
        f"peak={res.heap_peak_bytes / 1024:.1f} KiB | rtts={res.rtts_total}",
        flush=True,
    )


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
