"""pgdorm benchmark module implementing the upstream `tortoise/orm-benchmarks` A-K protocol.

Reads the same environment variables as upstream (`DBTYPE`, `PASSWORD`, `PGPORT`, `TEST`,
`ITERATIONS`, `CONCURRENTS`) and emits identical `<ORM>, <A..K>: Rows/sec: <val>` lines.
"""

import asyncio
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from random import choice, randint, randrange
from typing import Any

import pgdorm as pg
from bench.metrics import ensure_release_pgdorm

LEVEL_CHOICE = [10, 20, 30, 40, 50]
_DEFAULT_TEXT = "Moo,Foo,Baa,Waa,Moo,Foo,Baa,Waa,Moo,Foo,Baa,Waa"
_DEFAULT_JSON: dict[str, Any] = {"a": 1, "b": "b", "c": [2], "d": {"e": 3}, "f": True}


def _now() -> datetime:
    return datetime.now(UTC)


def _chunk_rows(objs: list[Any], concurrents: int) -> list[list[Any]]:
    chunk = max(1, len(objs) // concurrents)
    return [objs[i * chunk : ((i + 1) * chunk) - 1] for i in range(concurrents)]


def _make_tables(
    test_num: int,
) -> tuple[type[pg.Table], tuple[type[pg.Table], ...], tuple[str, ...]]:
    if test_num == 1:

        class Journal(pg.Table, schema="public"):
            journal_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
            recorded_at: pg.Col[datetime] = pg.col(default_factory=_now)
            level: pg.Col[pg.Int2] = pg.col(index=True)
            text: pg.Col[str] = pg.col(index=True)

        return Journal, (Journal,), ("journal_id", "recorded_at", "level", "text")

    if test_num == 2:

        class Journal(pg.Table, schema="public"):
            journal_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
            recorded_at: pg.Col[datetime] = pg.col(default_factory=_now)
            level: pg.Col[pg.Int2] = pg.col(index=True)
            text: pg.Col[str] = pg.col(index=True)
            parent_id: pg.Col[pg.Int4 | None] = pg.col(default=None, index=True)

        class JournalRelated(pg.Table, schema="public"):
            journal_related_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
            journal_id: pg.Col[pg.Int4] = pg.fk(Journal, on_delete=pg.enums.OnDelete.CASCADE)
            from_journal_id: pg.Col[pg.Int4] = pg.fk(Journal, on_delete=pg.enums.OnDelete.CASCADE)

        return (
            Journal,
            (Journal, JournalRelated),
            ("journal_id", "recorded_at", "level", "text", "parent_id"),
        )

    # Test 3: Wide (35 columns matching upstream tortoise/orm-benchmarks TEST=3)
    class Journal(pg.Table, schema="public"):
        journal_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
        recorded_at: pg.Col[datetime] = pg.col(default_factory=_now)
        level: pg.Col[pg.Int2] = pg.col(index=True)
        text: pg.Col[str] = pg.col(index=True)

        col_float1: pg.Col[float] = pg.col(default=2.2)
        col_smallint1: pg.Col[pg.Int2] = pg.col(default=2)
        col_int1: pg.Col[pg.Int4] = pg.col(default=2_000_000)
        col_bigint1: pg.Col[int] = pg.col(default=99_999_999)
        col_char1: pg.Col[str] = pg.col(default="value1")
        col_text1: pg.Col[str] = pg.col(default=_DEFAULT_TEXT)
        col_decimal1: pg.Col[Decimal] = pg.col(default=Decimal("2.2"))
        col_json1: pg.Col[pg.Jsonb[dict[str, Any]]] = pg.col(
            default_factory=lambda: dict(_DEFAULT_JSON)
        )

        col_float2: pg.Col[float | None] = pg.col(default=None)
        col_smallint2: pg.Col[pg.Int2 | None] = pg.col(default=None)
        col_int2: pg.Col[pg.Int4 | None] = pg.col(default=None)
        col_bigint2: pg.Col[int | None] = pg.col(default=None)
        col_char2: pg.Col[str | None] = pg.col(default=None)
        col_text2: pg.Col[str | None] = pg.col(default=None)
        col_decimal2: pg.Col[Decimal | None] = pg.col(default=None)
        col_json2: pg.Col[pg.Jsonb[dict[str, Any]] | None] = pg.col(default=None)

        col_float3: pg.Col[float] = pg.col(default=2.2)
        col_smallint3: pg.Col[pg.Int2] = pg.col(default=2)
        col_int3: pg.Col[pg.Int4] = pg.col(default=2_000_000)
        col_bigint3: pg.Col[int] = pg.col(default=99_999_999)
        col_char3: pg.Col[str] = pg.col(default="value1")
        col_text3: pg.Col[str] = pg.col(default=_DEFAULT_TEXT)
        col_decimal3: pg.Col[Decimal] = pg.col(default=Decimal("2.2"))
        col_json3: pg.Col[pg.Jsonb[dict[str, Any]]] = pg.col(
            default_factory=lambda: dict(_DEFAULT_JSON)
        )

        col_float4: pg.Col[float | None] = pg.col(default=None)
        col_smallint4: pg.Col[pg.Int2 | None] = pg.col(default=None)
        col_int4: pg.Col[pg.Int4 | None] = pg.col(default=None)
        col_bigint4: pg.Col[int | None] = pg.col(default=None)
        col_char4: pg.Col[str | None] = pg.col(default=None)
        col_text4: pg.Col[str | None] = pg.col(default=None)
        col_decimal4: pg.Col[Decimal | None] = pg.col(default=None)
        col_json4: pg.Col[pg.Jsonb[dict[str, Any]] | None] = pg.col(default=None)

    col_names = tuple(Journal.__pg_columns__.keys())
    return Journal, (Journal,), col_names


@dataclass(frozen=True, kw_only=True, slots=True)
class _PreparedQueries:
    ins: Any
    ins_no_ret: Any
    filter_all: Any
    filter_small: Any
    filter_tuples: Any
    upd_whole: Any
    upd_part: Any
    delete: Any


@dataclass(frozen=True, kw_only=True, slots=True)
class _BenchCtx:
    pool: pg.Pool
    journal: type[pg.Table]
    j_any: Any
    col_names: tuple[str, ...]
    concurrents: int
    iters: int
    count: int
    prepared: _PreparedQueries
    label: str = "pgdorm"


def _prepare_queries(
    journal: type[pg.Table],
    j_any: Any,
    select_cols: tuple[Any, ...],
) -> _PreparedQueries:
    # Idiomatic compile-once templates bound per call and pipelined inside transactions.
    return _PreparedQueries(
        ins=pg.prepare(
            lambda ts, lvl, txt: (
                pg.insert(journal)
                .values(j_any(recorded_at=ts, level=lvl, text=txt))
                .returning(j_any.journal_id)
            )
        ),
        ins_no_ret=pg.prepare(
            lambda ts, lvl, txt: pg.insert(journal).values(
                j_any(recorded_at=ts, level=lvl, text=txt)
            )
        ),
        filter_all=pg.prepare(lambda lvl: pg.select(journal).where(j_any.level == lvl)),
        filter_small=pg.prepare(
            lambda lvl, after_id: (
                pg.select(journal)
                .where((j_any.level == lvl) & (j_any.journal_id > after_id))
                .order_by(j_any.journal_id.asc())
                .limit(20)
            )
        ),
        filter_tuples=pg.prepare(
            lambda lvl: pg.select(journal).columns(*select_cols).where(j_any.level == lvl)
        ),
        upd_whole=pg.prepare(
            lambda pk, lvl, txt: (
                pg.update(journal).set(level=lvl, text=txt).where(j_any.journal_id == pk)
            )
        ),
        upd_part=pg.prepare(
            lambda pk, lvl: pg.update(journal).set(level=lvl).where(j_any.journal_id == pk)
        ),
        delete=pg.prepare(lambda pk: pg.delete(journal).where(j_any.journal_id == pk)),
    )


def _print_rate(label: str, code: str, rows: int, elapsed: float) -> None:
    print(f"{label}, {code}: Rows/sec: {rows / elapsed: 10.2f}", flush=True)


async def _bench_insert_single(ctx: _BenchCtx, n: int) -> None:
    for i in range(n):
        await ctx.pool.one(
            ctx.prepared.ins.bind(_now(), choice(LEVEL_CHOICE), f"Insert from A, item {i}")
        )


async def _bench_insert_batch(ctx: _BenchCtx, n: int) -> None:
    async with ctx.pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        for i in range(n):
            pipe.add(
                ctx.prepared.ins_no_ret.bind(
                    _now(), choice(LEVEL_CHOICE), f"Insert from B, item {i}"
                )
            )


async def _bench_insert_bulk(ctx: _BenchCtx, n: int) -> None:
    rows = [
        ctx.j_any(level=choice(LEVEL_CHOICE), text=f"Insert from C, item {i}") for i in range(n)
    ]
    await ctx.pool.execute(pg.insert_many(ctx.journal, rows))


async def _run_inserts(ctx: _BenchCtx) -> None:
    per_worker = ctx.count // ctx.concurrents
    for code, fn in (
        ("A", _bench_insert_single),
        ("B", _bench_insert_batch),
        ("C", _bench_insert_bulk),
    ):
        t0 = time.perf_counter()
        await asyncio.gather(*[fn(ctx, per_worker) for _ in range(ctx.concurrents)])
        _print_rate(ctx.label, code, ctx.count, time.perf_counter() - t0)


async def _bench_filter_all(ctx: _BenchCtx, inrange: int) -> int:
    n = 0
    for _ in range(inrange):
        for lvl in LEVEL_CHOICE:
            n += len(await ctx.pool.all(ctx.prepared.filter_all.bind(lvl)))
    return n


async def _bench_filter_small(ctx: _BenchCtx, e_loops: int) -> int:
    n = 0
    for _ in range(e_loops):
        for lvl in LEVEL_CHOICE:
            after_id = randrange(max(1, ctx.iters - 20))
            n += len(await ctx.pool.all(ctx.prepared.filter_small.bind(lvl, after_id)))
    return n


async def _bench_get_by_pk(ctx: _BenchCtx, n: int, maxval: int) -> None:
    for _ in range(n):
        await ctx.pool.get(ctx.journal, randint(1, maxval))


async def _bench_filter_dicts(ctx: _BenchCtx, inrange: int) -> int:
    n = 0
    for _ in range(inrange):
        for lvl in LEVEL_CHOICE:
            rows = await ctx.pool.all(ctx.prepared.filter_tuples.bind(lvl))
            n += len([dict(zip(ctx.col_names, row, strict=False)) for row in rows])
    return n


async def _bench_filter_tuples(ctx: _BenchCtx, inrange: int) -> int:
    n = 0
    for _ in range(inrange):
        for lvl in LEVEL_CHOICE:
            n += len(await ctx.pool.all(ctx.prepared.filter_tuples.bind(lvl)))
    return n


async def _run_reads(ctx: _BenchCtx) -> None:
    inrange = max(1, 10 // ctx.concurrents)
    e_loops = max(1, ctx.iters // 10 // ctx.concurrents)
    maxval, f_count = max(1, ctx.iters - 1), ctx.count * 2

    t0 = time.perf_counter()
    d_rows = sum(
        await asyncio.gather(*[_bench_filter_all(ctx, inrange) for _ in range(ctx.concurrents)])
    )
    _print_rate(ctx.label, "D", d_rows, time.perf_counter() - t0)

    # E: Filter small (limit 20; keyset window since pgdorm intentionally omits OFFSET)
    t0 = time.perf_counter()
    e_rows = sum(
        await asyncio.gather(*[_bench_filter_small(ctx, e_loops) for _ in range(ctx.concurrents)])
    )
    _print_rate(ctx.label, "E", e_rows, time.perf_counter() - t0)

    t0 = time.perf_counter()
    await asyncio.gather(
        *[_bench_get_by_pk(ctx, f_count // ctx.concurrents, maxval) for _ in range(ctx.concurrents)]
    )
    _print_rate(ctx.label, "F", f_count, time.perf_counter() - t0)

    t0 = time.perf_counter()
    g_rows = sum(
        await asyncio.gather(*[_bench_filter_dicts(ctx, inrange) for _ in range(ctx.concurrents)])
    )
    _print_rate(ctx.label, "G", g_rows, time.perf_counter() - t0)

    t0 = time.perf_counter()
    h_rows = sum(
        await asyncio.gather(*[_bench_filter_tuples(ctx, inrange) for _ in range(ctx.concurrents)])
    )
    _print_rate(ctx.label, "H", h_rows, time.perf_counter() - t0)


async def _bench_update_whole(ctx: _BenchCtx, objs: list[Any]) -> int:
    async with ctx.pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        for obj in objs:
            pipe.add(
                ctx.prepared.upd_whole.bind(
                    obj.journal_id, choice(LEVEL_CHOICE), f"{obj.text} Update"
                )
            )
    return len(objs)


async def _bench_update_part(ctx: _BenchCtx, objs: list[Any]) -> int:
    async with ctx.pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        for obj in objs:
            pipe.add(ctx.prepared.upd_part.bind(obj.journal_id, choice(LEVEL_CHOICE)))
    return len(objs)


async def _bench_delete(ctx: _BenchCtx, objs: list[Any]) -> int:
    async with ctx.pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        for obj in objs:
            pipe.add(ctx.prepared.delete.bind(obj.journal_id))
    return len(objs)


async def _run_mutations(ctx: _BenchCtx) -> None:
    for code, fn in (
        ("I", _bench_update_whole),
        ("J", _bench_update_part),
        ("K", _bench_delete),
    ):
        slices = _chunk_rows(await ctx.pool.all(pg.select(ctx.journal)), ctx.concurrents)
        t0 = time.perf_counter()
        rows = sum(await asyncio.gather(*[fn(ctx, s) for s in slices]))
        _print_rate(ctx.label, code, rows, time.perf_counter() - t0)


async def run_pgdorm_suite() -> None:
    ensure_release_pgdorm()
    test_num = int(os.environ.get("TEST", "1"))
    concurrents = int(os.environ.get("CONCURRENTS", "10"))
    iters = int(os.environ.get("ITERATIONS", "1000"))
    count = (iters // concurrents) * concurrents
    pw = os.environ.get("PASSWORD", "")
    port = os.environ.get("PGPORT", "5432")
    dsn = f"postgresql://postgres:{pw}@127.0.0.1:{port}/tbench"

    journal, all_tables, col_names = _make_tables(test_num)
    j_any: Any = journal
    select_cols = tuple(getattr(journal, c) for c in col_names)
    prepared = _prepare_queries(journal, j_any, select_cols)

    pool = await pg.Pool.connect(dsn, max_size=concurrents)
    try:
        await pool.create_all(*all_tables)
        ctx = _BenchCtx(
            pool=pool,
            journal=journal,
            j_any=j_any,
            col_names=col_names,
            concurrents=concurrents,
            iters=iters,
            count=count,
            prepared=prepared,
        )
        await _run_inserts(ctx)
        await _run_reads(ctx)
        await _run_mutations(ctx)
    finally:
        await pool.close()


def main() -> None:
    asyncio.run(run_pgdorm_suite())


if __name__ == "__main__":
    main()
