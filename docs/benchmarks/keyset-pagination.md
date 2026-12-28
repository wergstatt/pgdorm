# 6 · Keyset Pagination (`keyset_pagination`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Walk **10 consecutive cursor pages of 50 rows** (`500` hydrated `DoorEvent` rows total) ordered by composite `(recorded_at DESC, door_event_id DESC)` against a matching B-tree index. `pgdorm` compiles `Select.seek_after(ts, eid)` directly into PostgreSQL's row-value comparison `(recorded_at, door_event_id) < ($1, $2)` — both ad-hoc and hoisted once via [`pgd.prepare()`](../guide/prepared-queries.md) — completing in **10 RTTs** (exactly 1 RTT per page, with zero session `BEGIN`/`ROLLBACK` overhead).

## Chart & metrics

![Keyset pagination benchmark chart](../assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **10** | **35.4M** (23.2M + 12.2M) | 347.6 KiB | 0.60 ms | 870 B / 36.0 KiB | 5.73 ms |
| **pgdorm** | **10** | **35.9M** (25.4M + 10.4M) | 73.4 KiB | 0.61 ms | 872 B / 37.6 KiB | 11.32 ms |
| Django ORM | **10** | **55.0M** (39.2M + 15.8M) | 110.4 KiB | 0.63 ms | 4.3 KiB / 40.0 KiB | 9.29 ms |
| SQLAlchemy 2 | **12** | **47.5M** (36.5M + 11.0M) | 437.7 KiB | 0.36 ms | 833 B / 36.0 KiB | 8.75 ms |
| SQLModel | **12** | **52.7M** (41.7M + 11.0M) | 449.7 KiB | 0.36 ms | 833 B / 36.0 KiB | 9.64 ms |
| SQLDataclass | **12** | **54.9M** (44.0M + 10.8M) | 340.7 KiB | 0.37 ms | 833 B / 36.0 KiB | 8.82 ms |
| Oxyde | **20** | **46.9M** (27.2M + 19.6M) | 363.8 KiB | 0.47 ms | 964 B / 38.0 KiB | 7.62 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Typed row-value seeks + `pgd.prepare()` across paginated feeds**
>
> Keyset pagination is inherently sequential across pages (page `N+1` needs the last `(recorded_at, door_event_id)` cursor from page `N`), making every unnecessary session `BEGIN`/`ROLLBACK` or `RESET ALL` round trip show up directly in the wire count. `pgdorm`'s `.seek_after()` enforces deterministic tie-breaking at query-build time and composes directly with `pgd.prepare()` to eliminate per-page AST compilation.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code keyset_pagination -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **10 RTTs** · **25.4M** instr (`pgd.prepare()`) / **31.6M** instr (ad-hoc) · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
@cache
def _prep_keyset_pair(page_size: int) -> tuple[Any, Any]:
    from bench.adapters.pgdorm_adapter import DoorEvent

    first = pgd.prepare(
        pgd.select(DoorEvent)
        .order_by(DoorEvent.recorded_at.desc(), DoorEvent.door_event_id.desc())
        .limit(page_size)
    )
    nxt = pgd.prepare(
        lambda ts, eid: (
            pgd.select(DoorEvent)
            .order_by(DoorEvent.recorded_at.desc(), DoorEvent.door_event_id.desc())
            .seek_after(ts, eid)
            .limit(page_size)
        )
    )
    return first, nxt


async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
    from bench.adapters.pgdorm_adapter import DoorEvent

    assert self._pool is not None
    base = (
        pgd.select(DoorEvent)
        .order_by(DoorEvent.recorded_at.desc(), DoorEvent.door_event_id.desc())
        .limit(page_size)
    )
    out: list[int] = []
    cursor: tuple[datetime, int] | None = None
    for _ in range(pages):
        stmt = base if cursor is None else base.seek_after(*cursor)
        batch = await self._pool.all(stmt)
        if not batch:
            break
        out.extend(int(r.door_event_id) for r in batch)
        last = batch[-1]
        cursor = (last.recorded_at, int(last.door_event_id))
    return out


async def keyset_paginate_events_prepared(self, pages: int, page_size: int) -> list[int]:
    assert self._pool is not None
    prep_first, prep_next = _prep_keyset_pair(page_size)
    out: list[int] = []
    cursor: tuple[datetime, int] | None = None
    for _ in range(pages):
        batch = (
            await self._pool.all(prep_first.bind())
            if cursor is None
            else await self._pool.all(prep_next.bind(ts=cursor[0], eid=cursor[1]))
        )
        if not batch:
            break
        out.extend(int(r.door_event_id) for r in batch)
        last = batch[-1]
        cursor = (last.recorded_at, int(last.door_event_id))
    return out
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **12 RTTs** · **44.0M** instr · 8.82 ms · [`pg_native_sqldataclass.py`](../../bench/adapters/pg_native_sqldataclass.py)

```python title="bench/adapters/pg_native_sqldataclass.py"
async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
    from bench.adapters.sqldataclass_adapter import _SDCEvent

    assert self._engine is not None
    te = _SDCEvent.__table__
    out: list[int] = []
    cursor: tuple[datetime, int] | None = None
    async with self._engine.connect() as conn:
        for _ in range(pages):
            stmt = select(te)
            if cursor is not None:
                stmt = stmt.where(
                    sa.tuple_(te.c.recorded_at, te.c.door_event_id)
                    < sa.tuple_(cursor[0], cursor[1])
                )
            stmt = stmt.order_by(te.c.recorded_at.desc(), te.c.door_event_id.desc()).limit(
                page_size
            )
            batch = [_SDCEvent(**dict(r)) for r in (await conn.execute(stmt)).mappings()]
            if not batch:
                break
            out.extend(int(r.door_event_id or 0) for r in batch)
            last = batch[-1]
            cursor = (last.recorded_at, int(last.door_event_id or 0))
    return out
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **20 RTTs** · **27.2M** instr · 7.62 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

```python title="bench/adapters/pg_native_oxyde.py"
async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
    from bench.adapters.oxyde_adapter import OxEvent

    out: list[int] = []
    cursor: tuple[datetime, int] | None = None
    for _ in range(pages):
        qs = OxEvent.objects.query()
        if cursor is not None:
            qs = qs.filter(
                Q(recorded_at__lt=cursor[0])
                | (Q(recorded_at=cursor[0]) & Q(door_event_id__lt=cursor[1]))
            )
        batch = await qs.order_by("-recorded_at", "-door_event_id").limit(page_size).all()
        if not batch:
            break
        out.extend(int(r.door_event_id) for r in batch if r.door_event_id is not None)
        last = batch[-1]
        cursor = (last.recorded_at, int(last.door_event_id or 0))
    return out
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **10 RTTs** · **23.2M** instr · 5.73 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

```python title="bench/adapters/pg_native_iceaxe.py"
async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
    from bench.adapters.iceaxe_adapter import _IxEvent

    assert self._conn is not None
    out: list[int] = []
    cursor: tuple[datetime, int] | None = None
    for _ in range(pages):
        stmt = select(_IxEvent)
        if cursor is not None:
            stmt = stmt.where(
                or_(
                    _IxEvent.recorded_at < cursor[0],
                    and_(
                        _IxEvent.recorded_at == cursor[0],
                        _IxEvent.door_event_id < cursor[1],
                    ),
                )
            )
        stmt = (
            stmt.order_by(_IxEvent.recorded_at, "DESC")
            .order_by(_IxEvent.door_event_id, "DESC")
            .limit(page_size)
        )
        batch = await self._conn.exec(stmt)
        if not batch:
            break
        out.extend(int(r.door_event_id or 0) for r in batch)
        last = batch[-1]
        cursor = (last.recorded_at, int(last.door_event_id or 0))
    return out
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **12 RTTs** · **36.5M** instr · 8.75 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

```python title="bench/adapters/pg_native_sa.py"
async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
    assert self._session_factory is not None
    ev_cls = self._event_cls
    out: list[int] = []
    cursor: tuple[datetime, int] | None = None
    async with self._session_factory() as s:
        for _ in range(pages):
            stmt = select(ev_cls)
            if cursor is not None:
                stmt = stmt.where(
                    sa.tuple_(ev_cls.recorded_at, ev_cls.door_event_id)
                    < sa.tuple_(cursor[0], cursor[1])
                )
            stmt = stmt.order_by(ev_cls.recorded_at.desc(), ev_cls.door_event_id.desc()).limit(
                page_size
            )
            batch = list((await s.scalars(stmt)).all())
            if not batch:
                break
            out.extend(int(r.door_event_id) for r in batch)
            last = batch[-1]
            cursor = (last.recorded_at, int(last.door_event_id))
    return out
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **12 RTTs** · **41.7M** instr · 9.64 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

```python title="bench/adapters/pg_native_sqlmodel.py"
async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
    assert self._session_factory is not None
    ev_cls = self._event_cls
    out: list[int] = []
    cursor: tuple[datetime, int] | None = None
    async with self._session_factory() as s:
        for _ in range(pages):
            stmt = select(ev_cls)
            if cursor is not None:
                stmt = stmt.where(
                    sa.tuple_(col(ev_cls.recorded_at), col(ev_cls.door_event_id))
                    < sa.tuple_(cursor[0], cursor[1])
                )
            stmt = stmt.order_by(
                col(ev_cls.recorded_at).desc(), col(ev_cls.door_event_id).desc()
            ).limit(page_size)
            batch = list((await s.exec(stmt)).all())
            if not batch:
                break
            out.extend(int(r.door_event_id) for r in batch)
            last = batch[-1]
            cursor = (last.recorded_at, int(last.door_event_id))
    return out
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **10 RTTs** · **39.2M** instr · 9.29 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
    assert self._Event is not None
    out: list[int] = []
    cursor: tuple[datetime, int] | None = None
    for _ in range(pages):
        qs = self._Event.objects.all()
        if cursor is not None:
            qs = qs.filter(
                Q(recorded_at__lt=cursor[0])
                | Q(recorded_at=cursor[0], door_event_id__lt=cursor[1])
            )
        batch = list(qs.order_by("-recorded_at", "-door_event_id")[:page_size])
        if not batch:
            break
        out.extend(int(r.door_event_id) for r in batch)
        last = batch[-1]
        cursor = (last.recorded_at, int(last.door_event_id))
    return out
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 5 · Point Lookup](point-lookup.md) | [7 · Deep Stay Graph →](deep-join-graph.md) |
<!-- /dorm:nav -->
