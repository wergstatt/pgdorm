# 5 · Single-Row Point Lookup (`point_lookup`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Fetch **1 single row by primary key** using a fresh, un-prepared query (`pgd.select(Guest).where(Guest.guest_id == gid)`), without pre-compiling.

This is the simplest everyday ORM query, and a clear trade-off on a 0 ms localhost link: lightweight Cython/Rust-backed drivers (`Iceaxe`, `Oxyde`) and sync `Django ORM` edge out `pgdorm` on raw localhost wall-clock latency (`asyncio` + `psycopg` driver overhead + per-call Python AST compilation). Pre-compiling hot lookups once with `pgd.prepare()` eliminates per-call AST compilation (`<!-- dorm:benchval point_lookup.pgdorm.instr -->1.6M<!-- /dorm:benchval -->` → `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.instr -->1.6M<!-- /dorm:benchval -->`, trimming median latency from `<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->1.56 ms<!-- /dorm:benchval -->` to `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.wall_ms -->1.50 ms<!-- /dorm:benchval -->`) while keeping **1 RTT** vs `2–3` RTTs in pooled `asyncpg` and `sqlx` peers.

## Chart & metrics

![Single-row ad-hoc point lookups total CPU instructions chart](../assets/art/diagrams/bench-point-lookup.svg)

<!-- dorm:bench point_lookup -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| Iceaxe | **1.3M** (612k + 733k) | 1 | 0.03 ms | 0.73 ms |
| Oxyde | **1.5M** (691k + 844k) | 2 | 0.03 ms | 0.88 ms |
| SeaORM (Rust) | **1.7M** (327k + 1.4M) | 3 | 0.03 ms | 0.72 ms |
| Django ORM | **1.8M** (950k + 811k) | 1 | 0.02 ms | 0.96 ms |
| **pgdorm** | **2.3M** (1.6M + 759k) | 1 | 0.07 ms | 1.50 ms |
| SQLModel | **3.1M** (1.6M + 1.6M) | 3 | 0.04 ms | 1.81 ms |
| SQLAlchemy 2 | **3.2M** (1.5M + 1.7M) | 3 | 0.03 ms | 1.82 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: When to reach for `pgd.prepare()` (or `in_any()`)**
>
> - **Single-row hot endpoints**: hoist `GET_GUEST = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int)))` to module scope once and bind `GET_GUEST.bind(gid=gid)` at request time — removing per-call Python AST construction and SQL compilation while keeping 100% static typing and remaining effective behind PgBouncer (`prepared_statements=False`; see the [Prepared Queries Guide](../guide/prepared-queries.md)).
> - **Loops over known IDs**: whenever you already have a list of IDs, `Guest.guest_id.in_any(ids)` collapses 50 sequential RTTs into **1 RTT** with a single constant `= ANY($1)` prepared shape.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code point_lookup -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **1.6M** instr · 1.56 ms · [`stay_pgdorm.py`](../../bench/adapters/stay_pgdorm.py)

```python title="bench/adapters/stay_pgdorm.py"
_PREP_GUEST = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int)))


async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._pool is not None
    out: list[str] = []
    for gid in ids:
        row = await self._pool.one(pgd.select(Guest).where(Guest.guest_id == gid))
        out.append(f"{row.first_name} {row.last_name}")
    return out


async def point_lookup_guests_prepared(self, ids: list[int]) -> list[str]:
    assert self._pool is not None
    out: list[str] = []
    for gid in ids:
        row = await self._pool.one(_PREP_GUEST.bind(gid=gid))
        out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **3 RTTs** · **327k** instr · 0.72 ms · [`scenarios/stay.rs`](../../bench/rust_seaorm/src/scenarios/stay.rs)

```rust title="bench/rust_seaorm/src/scenarios/stay.rs"
pub async fn point_lookup_guests(
    db: &DatabaseConnection,
    ids: &[i64],
) -> Result<Vec<String>, String> {
    let mut out = Vec::with_capacity(ids.len());
    for &gid in ids {
        let row = guest::Entity::find_by_id(gid)
            .one(db)
            .await
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("guest {gid} not found"))?;
        out.push(format!("{} {}", row.first_name, row.last_name));
    }
    Ok(out)
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **2 RTTs** · **691k** instr · 0.88 ms · [`stay_oxyde.py`](../../bench/adapters/stay_oxyde.py)

```python title="bench/adapters/stay_oxyde.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    out: list[str] = []
    for gid in ids:
        row = await OxGuest.objects.get(guest_id=gid)
        out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **1 RTT** · **612k** instr · 0.73 ms · [`stay_iceaxe.py`](../../bench/adapters/stay_iceaxe.py)

```python title="bench/adapters/stay_iceaxe.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._conn is not None
    out: list[str] = []
    for gid in ids:
        row = await self._conn.get(IxGuest, gid)
        assert row is not None
        out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **3 RTTs** · **1.5M** instr · 1.82 ms · [`stay_sa.py`](../../bench/adapters/stay_sa.py)

```python title="bench/adapters/stay_sa.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._session_factory is not None
    out: list[str] = []
    async with self._session_factory() as s:
        for gid in ids:
            row = await s.get(SaGuest, gid)
            assert row is not None
            out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **1.6M** instr · 1.81 ms · [`stay_sqlmodel.py`](../../bench/adapters/stay_sqlmodel.py)

```python title="bench/adapters/stay_sqlmodel.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._session_factory is not None
    out: list[str] = []
    async with self._session_factory() as s:
        for gid in ids:
            row = await s.get(SmGuest, gid)
            assert row is not None
            out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **1 RTT** · **950k** instr · 0.96 ms · [`stay_django.py`](../../bench/adapters/stay_django.py)

```python title="bench/adapters/stay_django.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    _, _, _, guest_m, _, _, _, _ = build_django_stay_models()
    out: list[str] = []
    for gid in ids:
        g = guest_m.objects.get(pk=gid)
        out.append(f"{g.first_name} {g.last_name}")
    return out
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 3 · OLTP Read](bulk-read-oltp.md) | [5 · Split Load →](split-load.md) |
<!-- /dorm:nav -->
