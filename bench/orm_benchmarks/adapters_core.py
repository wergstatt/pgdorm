"""pgdorm (ad-hoc + prepared) and raw asyncpg control adapters for the A-K x 3-model suite."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar

import asyncpg

import pgdorm as pg
from bench.orm_benchmarks.spec import (
    WIDE_COL_NAMES,
    make_simple_row,
    make_wide_kwargs,
)


class ObJournal(pg.Table, strict_pk=False):
    id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    timestamp: pg.Col[datetime]
    level: pg.Col[pg.Int2]
    text: pg.Col[str]


class ObRelNode(pg.Table, strict_pk=False):
    id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    timestamp: pg.Col[datetime]
    level: pg.Col[pg.Int2]
    text: pg.Col[str]
    parent_id: pg.Col[pg.Int4 | None]


class ObRelTag(pg.Table, strict_pk=False):
    id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    name: pg.Col[str]


class ObRelNodeTag(pg.Table, strict_pk=False):
    id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    node_id: pg.Col[pg.Int4] = pg.fk(ObRelNode.id, on_delete="cascade")
    tag_id: pg.Col[pg.Int4] = pg.fk(ObRelTag.id, on_delete="cascade")


class ObWide(pg.Table, strict_pk=False):
    id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    timestamp: pg.Col[datetime]
    level: pg.Col[pg.Int2]
    text: pg.Col[str]
    i1: pg.Col[pg.Int4]
    i2: pg.Col[pg.Int4]
    i3: pg.Col[pg.Int4 | None]
    i4: pg.Col[pg.Int4 | None]
    b1: pg.Col[int]
    b2: pg.Col[int]
    b3: pg.Col[int | None]
    b4: pg.Col[int | None]
    f1: pg.Col[float]
    f2: pg.Col[float]
    f3: pg.Col[float | None]
    f4: pg.Col[float | None]
    s1: pg.Col[str]
    s2: pg.Col[str]
    s3: pg.Col[str | None]
    s4: pg.Col[str | None]
    fl1: pg.Col[bool]
    fl2: pg.Col[bool]
    fl3: pg.Col[bool | None]
    fl4: pg.Col[bool | None]
    d1: pg.Col[Decimal]
    d2: pg.Col[Decimal]
    d3: pg.Col[Decimal | None]
    d4: pg.Col[Decimal | None]
    dt1: pg.Col[date]
    dt2: pg.Col[date]
    dt3: pg.Col[date | None]
    dt4: pg.Col[date | None]
    ts1: pg.Col[datetime]
    ts2: pg.Col[datetime]
    ts3: pg.Col[datetime | None]
    ts4: pg.Col[datetime | None]


_PG_TABLES: dict[str, type[pg.Table]] = {
    "simple": ObJournal,
    "relations": ObRelNode,
    "wide": ObWide,
}
_PG_COL_NAMES: dict[str, tuple[str, ...]] = {
    "simple": ("id", "timestamp", "level", "text"),
    "relations": ("id", "timestamp", "level", "text", "parent_id"),
    "wide": ("id", *WIDE_COL_NAMES),
}


def _pg_select_cols(tbl: type[pg.Table], names: tuple[str, ...]) -> tuple[Any, ...]:
    return tuple(getattr(tbl, c) for c in names)


# Pre-compiled pg.prepare() queries for pgdorm_prepared
_PREP_INSERT_SIMPLE = pg.prepare(
    lambda ts, lvl, txt: (
        pg.insert(ObJournal)
        .values(ObJournal(timestamp=ts, level=lvl, text=txt))
        .returning(ObJournal.id)
    )
)
_PREP_INSERT_REL = pg.prepare(
    lambda ts, lvl, txt, pid: (
        pg.insert(ObRelNode)
        .values(ObRelNode(timestamp=ts, level=lvl, text=txt, parent_id=pid))
        .returning(ObRelNode.id)
    )
)


def _make_prep_filter_large(tbl: Any) -> Any:
    return pg.prepare(lambda lvl: pg.select(tbl).where(tbl.level == lvl))


def _make_prep_filter_small(tbl: Any) -> Any:
    return pg.prepare(
        lambda lvl: pg.select(tbl).where(tbl.level == lvl).order_by(tbl.id.asc()).limit(20)
    )


def _make_prep_filter_tuples(tbl: Any, cols: tuple[Any, ...]) -> Any:
    return pg.prepare(lambda lvl: pg.select(tbl).columns(*cols).where(tbl.level == lvl))


def _make_prep_update_partial(tbl: Any) -> Any:
    return pg.prepare(lambda pk, txt: pg.update(tbl).set(text=txt).where(tbl.id == pk))


def _make_prep_delete(tbl: Any) -> Any:
    return pg.prepare(lambda pk: pg.delete(tbl).where(tbl.id == pk))


_PREP_FILTER_LARGE = {m: _make_prep_filter_large(t) for m, t in _PG_TABLES.items()}
_PREP_FILTER_SMALL = {m: _make_prep_filter_small(t) for m, t in _PG_TABLES.items()}
_PG_SELECT_COLS: dict[str, tuple[Any, ...]] = {
    m: _pg_select_cols(t, _PG_COL_NAMES[m]) for m, t in _PG_TABLES.items()
}
_PREP_FILTER_TUPLES = {
    m: _make_prep_filter_tuples(t, _PG_SELECT_COLS[m]) for m, t in _PG_TABLES.items()
}
_PREP_UPDATE_PARTIAL = {m: _make_prep_update_partial(t) for m, t in _PG_TABLES.items()}
_PREP_UPDATE_WHOLE_SIMPLE = pg.prepare(
    lambda pk, ts, lvl, txt: (
        pg.update(ObJournal).set(timestamp=ts, level=lvl, text=txt).where(ObJournal.id == pk)
    )
)
_PREP_UPDATE_WHOLE_REL = pg.prepare(
    lambda pk, ts, lvl, txt, pid: (
        pg.update(ObRelNode)
        .set(timestamp=ts, level=lvl, text=txt, parent_id=pid)
        .where(ObRelNode.id == pk)
    )
)
_PREP_DELETE = {m: _make_prep_delete(t) for m, t in _PG_TABLES.items()}


class PgdormOpsAdapter:
    name = "pgdorm"
    label = "pgdorm (ad-hoc)"
    driver = "pgdorm-wire (Rust)"
    use_prepared = False

    def __init__(self) -> None:
        self._pool: pg.Pool | None = None
        self._root_id: int = 1

    def version(self) -> str:
        return pg.__version__

    async def connect(self, dsn: str, schema: str) -> None:
        self._pool = await pg.Pool.connect(dsn, max_size=4, search_path=schema)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def _build_model(self, model: str, seq: int) -> Any:
        if model == "simple":
            r = make_simple_row(seq)
            return ObJournal(timestamp=r.timestamp, level=r.level, text=r.text)
        if model == "relations":
            r = make_simple_row(seq)
            return ObRelNode(timestamp=r.timestamp, level=r.level, text=r.text, parent_id=None)
        return ObWide(**make_wide_kwargs(seq))

    async def op_a_insert_single(self, model: str, seq: int) -> int:
        assert self._pool is not None
        if self.use_prepared and model == "simple":
            r = make_simple_row(seq)
            (pk,) = await self._pool.one(_PREP_INSERT_SIMPLE.bind(r.timestamp, r.level, r.text))
            return int(pk)
        if self.use_prepared and model == "relations":
            r = make_simple_row(seq)
            (pk,) = await self._pool.one(_PREP_INSERT_REL.bind(r.timestamp, r.level, r.text, None))
            return int(pk)
        tbl = _PG_TABLES[model]
        obj = self._build_model(model, seq)
        (pk,) = await self._pool.one(pg.insert(tbl).values(obj).returning(tbl.id))  # type: ignore[attr-defined]
        return int(pk)

    async def op_b_insert_batch(self, model: str, seqs: list[int]) -> int:
        assert self._pool is not None
        tbl = _PG_TABLES[model]
        if self.use_prepared:
            async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
                for seq in seqs:
                    if model == "simple":
                        r = make_simple_row(seq)
                        pipe.add(_PREP_INSERT_SIMPLE.bind(r.timestamp, r.level, r.text))
                    elif model == "relations":
                        r = make_simple_row(seq)
                        pipe.add(_PREP_INSERT_REL.bind(r.timestamp, r.level, r.text, None))
                    else:
                        pipe.add(pg.insert(tbl).values(self._build_model(model, seq)))
            return len(seqs)
        async with self._pool.transaction() as tx:
            for seq in seqs:
                await tx.execute(pg.insert(tbl).values(self._build_model(model, seq)))
        return len(seqs)

    async def op_c_insert_bulk(self, model: str, seqs: list[int]) -> int:
        assert self._pool is not None
        tbl = _PG_TABLES[model]
        objs = [self._build_model(model, seq) for seq in seqs]
        return await self._pool.execute(pg.insert_many(tbl, objs))

    async def op_d_filter_large(self, model: str, level: int) -> int:
        assert self._pool is not None
        if self.use_prepared:
            rows = await self._pool.all(_PREP_FILTER_LARGE[model].bind(level))
        else:
            tbl = _PG_TABLES[model]
            rows = await self._pool.all(pg.select(tbl).where(tbl.level == level))  # type: ignore[attr-defined]
        return len(rows)

    async def op_e_filter_small(self, model: str, level: int) -> int:
        assert self._pool is not None
        if self.use_prepared:
            rows = await self._pool.all(_PREP_FILTER_SMALL[model].bind(level))
        else:
            tbl = _PG_TABLES[model]
            rows = await self._pool.all(
                pg.select(tbl)
                .where(tbl.level == level)  # type: ignore[attr-defined]
                .order_by(tbl.id.asc())  # type: ignore[attr-defined]
                .limit(20)
            )
        return len(rows)

    async def op_f_get_pk(self, model: str, pk: int) -> int:
        assert self._pool is not None
        row = await self._pool.get(_PG_TABLES[model], pk)
        assert row is not None
        return int(row.id)  # type: ignore[attr-defined]

    async def op_g_filter_dicts(self, model: str, level: int) -> int:
        assert self._pool is not None
        cols = _PG_COL_NAMES[model]
        if self.use_prepared:
            rows = await self._pool.all(_PREP_FILTER_TUPLES[model].bind(level))
        else:
            tbl = _PG_TABLES[model]
            rows = await self._pool.all(
                pg.select(tbl).columns(*_pg_select_cols(tbl, cols)).where(tbl.level == level)  # type: ignore[attr-defined]
            )
        dicts = [dict(zip(cols, row, strict=False)) for row in rows]
        return len(dicts)

    async def op_h_filter_tuples(self, model: str, level: int) -> int:
        assert self._pool is not None
        if self.use_prepared:
            rows = await self._pool.all(_PREP_FILTER_TUPLES[model].bind(level))
        else:
            tbl = _PG_TABLES[model]
            rows = await self._pool.all(
                pg.select(tbl)
                .columns(*_pg_select_cols(tbl, _PG_COL_NAMES[model]))
                .where(tbl.level == level)  # type: ignore[attr-defined]
            )
        return len(rows)

    async def op_i_update_whole(self, model: str, pk: int, seq: int) -> None:
        assert self._pool is not None
        if model == "simple":
            r = make_simple_row(seq)
            if self.use_prepared:
                await self._pool.execute(
                    _PREP_UPDATE_WHOLE_SIMPLE.bind(pk, r.timestamp, r.level, r.text)
                )
            else:
                await self._pool.execute(
                    pg.update(ObJournal)
                    .set(timestamp=r.timestamp, level=r.level, text=r.text)
                    .where(ObJournal.id == pk)
                )
        elif model == "relations":
            r = make_simple_row(seq)
            if self.use_prepared:
                await self._pool.execute(
                    _PREP_UPDATE_WHOLE_REL.bind(pk, r.timestamp, r.level, r.text, None)
                )
            else:
                await self._pool.execute(
                    pg.update(ObRelNode)
                    .set(timestamp=r.timestamp, level=r.level, text=r.text, parent_id=None)
                    .where(ObRelNode.id == pk)
                )
        else:
            kw = make_wide_kwargs(seq)
            await self._pool.execute(pg.update(ObWide).set(**kw).where(ObWide.id == pk))

    async def op_j_update_partial(self, model: str, pk: int, seq: int) -> None:
        assert self._pool is not None
        txt = f"upd-{seq:06d}"
        if self.use_prepared:
            await self._pool.execute(_PREP_UPDATE_PARTIAL[model].bind(pk, txt))
        else:
            tbl = _PG_TABLES[model]
            await self._pool.execute(pg.update(tbl).set(text=txt).where(tbl.id == pk))  # type: ignore[attr-defined]

    async def op_k_delete(self, model: str, pk: int) -> None:
        assert self._pool is not None
        if self.use_prepared:
            await self._pool.execute(_PREP_DELETE[model].bind(pk))
        else:
            tbl = _PG_TABLES[model]
            await self._pool.execute(pg.delete(tbl).where(tbl.id == pk))  # type: ignore[attr-defined]


class PgdormPreparedOpsAdapter(PgdormOpsAdapter):
    name = "pgdorm_prepared"
    label = "pgdorm (prepared + pipe)"
    use_prepared = True


class AsyncpgOpsAdapter:
    """Raw asyncpg driver control floor (direct SQL + statement cache, no ORM layer)."""

    name = "asyncpg"
    label = "asyncpg (raw floor)"
    driver = "asyncpg"

    _TABLES: ClassVar[dict[str, str]] = {
        "simple": "ob_journal",
        "relations": "ob_rel_node",
        "wide": "ob_wide",
    }

    def __init__(self) -> None:
        self._conn: asyncpg.Connection | None = None

    def version(self) -> str:
        return str(asyncpg.__version__)

    async def connect(self, dsn: str, schema: str) -> None:
        self._conn = await asyncpg.connect(dsn, server_settings={"search_path": schema})

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _insert_sql_and_vals(self, model: str, seq: int) -> tuple[str, tuple[Any, ...]]:
        if model == "simple":
            r = make_simple_row(seq)
            return (
                "INSERT INTO ob_journal (timestamp, level, text) VALUES ($1, $2, $3) RETURNING id",
                (r.timestamp, r.level, r.text),
            )
        if model == "relations":
            r = make_simple_row(seq)
            return (
                "INSERT INTO ob_rel_node (timestamp, level, text, parent_id) "
                "VALUES ($1, $2, $3, $4) RETURNING id",
                (r.timestamp, r.level, r.text, None),
            )
        kw = make_wide_kwargs(seq)
        cols = ", ".join(WIDE_COL_NAMES)
        phs = ", ".join(f"${i}" for i in range(1, len(WIDE_COL_NAMES) + 1))
        return (
            f"INSERT INTO ob_wide ({cols}) VALUES ({phs}) RETURNING id",
            tuple(kw[c] for c in WIDE_COL_NAMES),
        )

    async def op_a_insert_single(self, model: str, seq: int) -> int:
        assert self._conn is not None
        sql, vals = self._insert_sql_and_vals(model, seq)
        pk = await self._conn.fetchval(sql, *vals)
        return int(pk)

    async def op_b_insert_batch(self, model: str, seqs: list[int]) -> int:
        assert self._conn is not None
        async with self._conn.transaction():
            for seq in seqs:
                sql, vals = self._insert_sql_and_vals(model, seq)
                await self._conn.execute(sql.replace(" RETURNING id", ""), *vals)
        return len(seqs)

    async def op_c_insert_bulk(self, model: str, seqs: list[int]) -> int:
        assert self._conn is not None
        if model == "simple":
            sql = "INSERT INTO ob_journal (timestamp, level, text) VALUES ($1, $2, $3)"
            args = [(r.timestamp, r.level, r.text) for r in (make_simple_row(s) for s in seqs)]
        elif model == "relations":
            sql = (
                "INSERT INTO ob_rel_node (timestamp, level, text, parent_id) "
                "VALUES ($1, $2, $3, $4)"
            )
            args = [
                (r.timestamp, r.level, r.text, None) for r in (make_simple_row(s) for s in seqs)
            ]
        else:
            cols = ", ".join(WIDE_COL_NAMES)
            phs = ", ".join(f"${i}" for i in range(1, len(WIDE_COL_NAMES) + 1))
            sql = f"INSERT INTO ob_wide ({cols}) VALUES ({phs})"
            args = [tuple(make_wide_kwargs(s)[c] for c in WIDE_COL_NAMES) for s in seqs]
        async with self._conn.transaction():
            await self._conn.executemany(sql, args)
        return len(seqs)

    async def op_d_filter_large(self, model: str, level: int) -> int:
        assert self._conn is not None
        tbl = self._TABLES[model]
        rows = await self._conn.fetch(f"SELECT * FROM {tbl} WHERE level = $1", level)
        return len(rows)

    async def op_e_filter_small(self, model: str, level: int) -> int:
        assert self._conn is not None
        tbl = self._TABLES[model]
        rows = await self._conn.fetch(
            f"SELECT * FROM {tbl} WHERE level = $1 ORDER BY id ASC LIMIT 20", level
        )
        return len(rows)

    async def op_f_get_pk(self, model: str, pk: int) -> int:
        assert self._conn is not None
        tbl = self._TABLES[model]
        row = await self._conn.fetchrow(f"SELECT * FROM {tbl} WHERE id = $1", pk)
        assert row is not None
        return int(row["id"])

    async def op_g_filter_dicts(self, model: str, level: int) -> int:
        assert self._conn is not None
        tbl = self._TABLES[model]
        rows = await self._conn.fetch(f"SELECT * FROM {tbl} WHERE level = $1", level)
        dicts = [dict(r) for r in rows]
        return len(dicts)

    async def op_h_filter_tuples(self, model: str, level: int) -> int:
        assert self._conn is not None
        tbl = self._TABLES[model]
        rows = await self._conn.fetch(f"SELECT * FROM {tbl} WHERE level = $1", level)
        tuples = [tuple(r) for r in rows]
        return len(tuples)

    async def op_i_update_whole(self, model: str, pk: int, seq: int) -> None:
        assert self._conn is not None
        if model == "simple":
            r = make_simple_row(seq)
            await self._conn.execute(
                "UPDATE ob_journal SET timestamp = $1, level = $2, text = $3 WHERE id = $4",
                r.timestamp,
                r.level,
                r.text,
                pk,
            )
        elif model == "relations":
            r = make_simple_row(seq)
            await self._conn.execute(
                "UPDATE ob_rel_node SET timestamp = $1, level = $2, text = $3, parent_id = $4 "
                "WHERE id = $5",
                r.timestamp,
                r.level,
                r.text,
                None,
                pk,
            )
        else:
            kw = make_wide_kwargs(seq)
            sets = ", ".join(f"{c} = ${i}" for i, c in enumerate(WIDE_COL_NAMES, 1))
            vals = [kw[c] for c in WIDE_COL_NAMES] + [pk]
            await self._conn.execute(
                f"UPDATE ob_wide SET {sets} WHERE id = ${len(WIDE_COL_NAMES) + 1}", *vals
            )

    async def op_j_update_partial(self, model: str, pk: int, seq: int) -> None:
        assert self._conn is not None
        tbl = self._TABLES[model]
        await self._conn.execute(f"UPDATE {tbl} SET text = $1 WHERE id = $2", f"upd-{seq:06d}", pk)

    async def op_k_delete(self, model: str, pk: int) -> None:
        assert self._conn is not None
        tbl = self._TABLES[model]
        await self._conn.execute(f"DELETE FROM {tbl} WHERE id = $1", pk)
