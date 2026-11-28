"""pgdorm benchmark module implementing the upstream `tortoise/orm-benchmarks` A-K protocol.

Reads the same environment variables as upstream (`DBTYPE`, `PASSWORD`, `PGPORT`, `TEST`,
`ITERATIONS`, `CONCURRENTS`) and emits identical `<ORM>, <A..K>: Rows/sec: <val>` lines.
"""

import argparse
import asyncio
import os
import time
from datetime import UTC, datetime
from decimal import Decimal
from random import choice, randint, randrange
from typing import Any

import pgdorm as pg

LEVEL_CHOICE = [10, 20, 30, 40, 50]
_DEFAULT_TEXT = "Moo,Foo,Baa,Waa,Moo,Foo,Baa,Waa,Moo,Foo,Baa,Waa"
_DEFAULT_JSON: dict[str, Any] = {"a": 1, "b": "b", "c": [2], "d": {"e": 3}, "f": True}


def _now() -> datetime:
    return datetime.now(UTC)


def _make_tables(
    test_num: int,
) -> tuple[type[pg.Table], tuple[type[pg.Table], ...], tuple[str, ...]]:
    if test_num == 1:

        class Journal(pg.Table, strict_pk=False):
            id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
            timestamp: pg.Col[datetime] = pg.col(default_factory=_now)
            level: pg.Col[pg.Int2]
            text: pg.Col[str]

            __pg_indexes__ = (
                pg.Index("level", name="idx_journal_level"),
                pg.Index("text", name="idx_journal_text"),
            )

        return Journal, (Journal,), ("id", "timestamp", "level", "text")

    if test_num == 2:

        class Journal(pg.Table, strict_pk=False):
            id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
            timestamp: pg.Col[datetime] = pg.col(default_factory=_now)
            level: pg.Col[pg.Int2]
            text: pg.Col[str]
            parent_id: pg.Col[pg.Int4 | None] = pg.col(default=None)

            __pg_indexes__ = (
                pg.Index("level", name="idx_journal_level"),
                pg.Index("text", name="idx_journal_text"),
                pg.Index("parent_id", name="idx_journal_parent_id"),
            )

        class JournalRelated(pg.Table, strict_pk=False):
            id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
            journal_id: pg.Col[pg.Int4] = pg.fk(Journal.id, on_delete="cascade")
            journal_from_id: pg.Col[pg.Int4] = pg.fk(Journal.id, on_delete="cascade")

        return Journal, (Journal, JournalRelated), ("id", "timestamp", "level", "text", "parent_id")

    # Test 3: Wide (35 columns matching upstream tortoise/orm-benchmarks TEST=3)
    class Journal(pg.Table, strict_pk=False):
        id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
        timestamp: pg.Col[datetime] = pg.col(default_factory=_now)
        level: pg.Col[pg.Int2]
        text: pg.Col[str]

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

        __pg_indexes__ = (
            pg.Index("level", name="idx_journal_level"),
            pg.Index("text", name="idx_journal_text"),
        )

    col_names = tuple(Journal.__pg_columns__.keys())
    return Journal, (Journal,), col_names


async def run_pgdorm_suite(mode: str) -> None:
    test_num = int(os.environ.get("TEST", "1"))
    concurrents = int(os.environ.get("CONCURRENTS", "10"))
    iters = int(os.environ.get("ITERATIONS", "1000"))
    count = (iters // concurrents) * concurrents
    pw = os.environ.get("PASSWORD", "")
    port = os.environ.get("PGPORT", "5432")
    dsn = f"postgresql://postgres:{pw}@127.0.0.1:{port}/tbench"

    prepared = mode == "prepared"
    label = "pgdorm (prepared + pipe)" if prepared else "pgdorm"

    Journal, all_tables, col_names = _make_tables(test_num)
    j_any: Any = Journal
    select_cols = tuple(getattr(Journal, c) for c in col_names)

    # Pre-compiled templates used when mode == "prepared"
    p_ins = pg.prepare(
        lambda ts, lvl, txt: (
            pg.insert(Journal).values(j_any(timestamp=ts, level=lvl, text=txt)).returning(j_any.id)
        )
    )
    p_ins_no_ret = pg.prepare(
        lambda ts, lvl, txt: pg.insert(Journal).values(j_any(timestamp=ts, level=lvl, text=txt))
    )
    p_filter_all = pg.prepare(lambda lvl: pg.select(Journal).where(j_any.level == lvl))
    p_filter_small = pg.prepare(
        lambda lvl, after_id: (
            pg.select(Journal)
            .where((j_any.level == lvl) & (j_any.id > after_id))
            .order_by(j_any.id.asc())
            .limit(20)
        )
    )
    p_filter_tuples = pg.prepare(
        lambda lvl: pg.select(Journal).columns(*select_cols).where(j_any.level == lvl)
    )
    p_upd_whole = pg.prepare(
        lambda pk, lvl, txt: pg.update(Journal).set(level=lvl, text=txt).where(j_any.id == pk)
    )
    p_upd_part = pg.prepare(lambda pk, lvl: pg.update(Journal).set(level=lvl).where(j_any.id == pk))
    p_del = pg.prepare(lambda pk: pg.delete(Journal).where(j_any.id == pk))

    pool = await pg.Pool.connect(dsn, max_size=concurrents)
    try:
        await pool.create_all(*all_tables)

        # A: Insert single
        async def _a(n: int) -> None:
            for i in range(n):
                lvl = choice(LEVEL_CHOICE)
                txt = f"Insert from A, item {i}"
                if prepared:
                    await pool.one(p_ins.bind(_now(), lvl, txt))
                else:
                    await pool.one(
                        pg.insert(Journal).values(j_any(level=lvl, text=txt)).returning(j_any.id)
                    )

        t0 = time.perf_counter()
        await asyncio.gather(*[_a(count // concurrents) for _ in range(concurrents)])
        dt = time.perf_counter() - t0
        print(f"{label}, A: Rows/sec: {count / dt: 10.2f}", flush=True)

        # B: Insert batch (1 transaction per coroutine)
        async def _b(n: int) -> None:
            if prepared:
                async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
                    for i in range(n):
                        pipe.add(
                            p_ins_no_ret.bind(
                                _now(), choice(LEVEL_CHOICE), f"Insert from B, item {i}"
                            )
                        )
            else:
                async with pool.transaction() as tx:
                    for i in range(n):
                        await tx.execute(
                            pg.insert(Journal).values(
                                j_any(level=choice(LEVEL_CHOICE), text=f"Insert from B, item {i}")
                            )
                        )

        t0 = time.perf_counter()
        await asyncio.gather(*[_b(count // concurrents) for _ in range(concurrents)])
        dt = time.perf_counter() - t0
        print(f"{label}, B: Rows/sec: {count / dt: 10.2f}", flush=True)

        # C: Insert bulk (UNNEST)
        async def _c(n: int) -> None:
            rows = [
                j_any(level=choice(LEVEL_CHOICE), text=f"Insert from C, item {i}") for i in range(n)
            ]
            await pool.execute(pg.insert_many(Journal, rows))

        t0 = time.perf_counter()
        await asyncio.gather(*[_c(count // concurrents) for _ in range(concurrents)])
        dt = time.perf_counter() - t0
        print(f"{label}, C: Rows/sec: {count / dt: 10.2f}", flush=True)

        # D: Filter large (all rows per level)
        inrange = max(1, 10 // concurrents)

        async def _d() -> int:
            n = 0
            for _ in range(inrange):
                for lvl in LEVEL_CHOICE:
                    stmt = (
                        p_filter_all.bind(lvl)
                        if prepared
                        else pg.select(Journal).where(j_any.level == lvl)
                    )
                    n += len(await pool.all(stmt))
            return n

        t0 = time.perf_counter()
        d_rows = sum(await asyncio.gather(*[_d() for _ in range(concurrents)]))
        dt = time.perf_counter() - t0
        print(f"{label}, D: Rows/sec: {d_rows / dt: 10.2f}", flush=True)

        # E: Filter small (limit 20; keyset window since pgdorm intentionally omits OFFSET)
        e_loops = max(1, iters // 10 // concurrents)

        async def _e() -> int:
            n = 0
            for _ in range(e_loops):
                for lvl in LEVEL_CHOICE:
                    after_id = randrange(max(1, iters - 20))
                    if prepared:
                        res = await pool.all(p_filter_small.bind(lvl, after_id))
                    else:
                        res = await pool.all(
                            pg.select(Journal)
                            .where((j_any.level == lvl) & (j_any.id > after_id))
                            .order_by(j_any.id.asc())
                            .limit(20)
                        )
                    n += len(res)
            return n

        t0 = time.perf_counter()
        e_rows = sum(await asyncio.gather(*[_e() for _ in range(concurrents)]))
        dt = time.perf_counter() - t0
        print(f"{label}, E: Rows/sec: {e_rows / dt: 10.2f}", flush=True)

        # F: Get by PK (2 * count random PKs)
        maxval = max(1, iters - 1)
        f_count = count * 2

        async def _f(n: int) -> None:
            for _ in range(n):
                await pool.get(Journal, randint(1, maxval))

        t0 = time.perf_counter()
        await asyncio.gather(*[_f(f_count // concurrents) for _ in range(concurrents)])
        dt = time.perf_counter() - t0
        print(f"{label}, F: Rows/sec: {f_count / dt: 10.2f}", flush=True)

        # G: Filter dicts
        async def _g() -> int:
            n = 0
            for _ in range(inrange):
                for lvl in LEVEL_CHOICE:
                    stmt = (
                        p_filter_tuples.bind(lvl)
                        if prepared
                        else pg.select(Journal).columns(*select_cols).where(j_any.level == lvl)
                    )
                    rows = await pool.all(stmt)
                    dicts = [dict(zip(col_names, row, strict=False)) for row in rows]
                    n += len(dicts)
            return n

        t0 = time.perf_counter()
        g_rows = sum(await asyncio.gather(*[_g() for _ in range(concurrents)]))
        dt = time.perf_counter() - t0
        print(f"{label}, G: Rows/sec: {g_rows / dt: 10.2f}", flush=True)

        # H: Filter tuples
        async def _h() -> int:
            n = 0
            for _ in range(inrange):
                for lvl in LEVEL_CHOICE:
                    stmt = (
                        p_filter_tuples.bind(lvl)
                        if prepared
                        else pg.select(Journal).columns(*select_cols).where(j_any.level == lvl)
                    )
                    n += len(await pool.all(stmt))
            return n

        t0 = time.perf_counter()
        h_rows = sum(await asyncio.gather(*[_h() for _ in range(concurrents)]))
        dt = time.perf_counter() - t0
        print(f"{label}, H: Rows/sec: {h_rows / dt: 10.2f}", flush=True)

        # I: Update whole (load all rows, update across 10 concurrent transactions)
        all_objs: list[Any] = await pool.all(pg.select(Journal))
        chunk = max(1, len(all_objs) // concurrents)
        slices_i = [all_objs[i * chunk : ((i + 1) * chunk) - 1] for i in range(concurrents)]

        async def _i(objs: list[Any]) -> int:
            if prepared:
                async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
                    for obj in objs:
                        pipe.add(
                            p_upd_whole.bind(obj.id, choice(LEVEL_CHOICE), f"{obj.text} Update")
                        )
            else:
                async with pool.transaction() as tx:
                    for obj in objs:
                        await tx.execute(
                            pg.update(Journal)
                            .set(level=choice(LEVEL_CHOICE), text=f"{obj.text} Update")
                            .where(j_any.id == obj.id)
                        )
            return len(objs)

        t0 = time.perf_counter()
        i_rows = sum(await asyncio.gather(*[_i(s) for s in slices_i]))
        dt = time.perf_counter() - t0
        print(f"{label}, I: Rows/sec: {i_rows / dt: 10.2f}", flush=True)

        # J: Update partial (single column `level`)
        all_objs_j: list[Any] = await pool.all(pg.select(Journal))
        chunk_j = max(1, len(all_objs_j) // concurrents)
        slices_j = [all_objs_j[i * chunk_j : ((i + 1) * chunk_j) - 1] for i in range(concurrents)]

        async def _j(objs: list[Any]) -> int:
            if prepared:
                async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
                    for obj in objs:
                        pipe.add(p_upd_part.bind(obj.id, choice(LEVEL_CHOICE)))
            else:
                async with pool.transaction() as tx:
                    for obj in objs:
                        await tx.execute(
                            pg.update(Journal)
                            .set(level=choice(LEVEL_CHOICE))
                            .where(j_any.id == obj.id)
                        )
            return len(objs)

        t0 = time.perf_counter()
        j_rows = sum(await asyncio.gather(*[_j(s) for s in slices_j]))
        dt = time.perf_counter() - t0
        print(f"{label}, J: Rows/sec: {j_rows / dt: 10.2f}", flush=True)

        # K: Delete
        all_objs_k: list[Any] = await pool.all(pg.select(Journal))
        chunk_k = max(1, len(all_objs_k) // concurrents)
        slices_k = [all_objs_k[i * chunk_k : ((i + 1) * chunk_k) - 1] for i in range(concurrents)]

        async def _k(objs: list[Any]) -> int:
            if prepared:
                async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
                    for obj in objs:
                        pipe.add(p_del.bind(obj.id))
            else:
                async with pool.transaction() as tx:
                    for obj in objs:
                        await tx.execute(pg.delete(Journal).where(j_any.id == obj.id))
            return len(objs)

        t0 = time.perf_counter()
        k_rows = sum(await asyncio.gather(*[_k(s) for s in slices_k]))
        dt = time.perf_counter() - t0
        print(f"{label}, K: Rows/sec: {k_rows / dt: 10.2f}", flush=True)
    finally:
        await pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run pgdorm under the tortoise/orm-benchmarks protocol."
    )
    parser.add_argument("--mode", choices=("standard", "prepared"), default="standard")
    args = parser.parse_args()
    asyncio.run(run_pgdorm_suite(args.mode))


if __name__ == "__main__":
    main()
