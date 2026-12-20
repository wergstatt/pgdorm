# 10 · Single-Row Ad-Hoc Point Lookups (`point_lookup`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Fetch **1 single row by primary key** using a fresh, un-prepared query (`pg.select(Guest).where(Guest.guest_id == gid)`), without pre-compiling.

This is the simplest everyday ORM query — and an **honest trade-off** on a 0 ms localhost link: sync single-row peers can edge out `pgdorm` on raw localhost wall-clock latency (`asyncio` + Rust Tokio wakeup overhead + per-call AST compilation across PyO3). Pre-compiling hot lookups once with `pg.prepare()` cuts `pgdorm`'s client CPU instructions by nearly 40% (`590k` → `365k`).

## Chart & metrics

![Single-row ad-hoc point lookups total CPU instructions chart](../assets/art/diagrams/bench-point-lookup.svg)

<!-- dorm:bench point_lookup -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| **pgdorm** | **1.1M** (365k + 756k) | 1 | 0.09 ms | 0.92 ms |
| SeaORM (Rust) | **1.8M** (319k + 1.4M) | 3 | 0.02 ms | 0.68 ms |
| Django ORM | **1.8M** (947k + 848k) | 1 | 0.02 ms | 0.83 ms |
| SQLAlchemy 2 | **3.1M** (1.5M + 1.6M) | 3 | 0.03 ms | 1.59 ms |
| SQLModel | **3.4M** (1.5M + 1.8M) | 3 | 0.03 ms | 1.72 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: When to reach for `pg.prepare()` (or `in_any()`)**
>
> - **Single-row hot endpoints**: hoist `GET_GUEST = pg.prepare(pg.select(Guest).where(Guest.guest_id == pg.param("gid", int)))` to module scope once and bind `GET_GUEST.bind(gid=gid)` at request time — cutting client CPU instructions roughly in half while keeping 100% static typing (see the [Prepared Queries Guide](../guide/prepared-queries.md)).
> - **Loops over known IDs**: whenever you already have a list of IDs, `Guest.guest_id.in_any(ids)` collapses 50 sequential RTTs into **1 RTT** with a single constant `= ANY($1)` prepared shape.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code point_lookup -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.125.0` (pgdorm-wire (Rust)) · **1 RTT** · **669k** instr · 0.74 ms · [`pgdorm_adapter.py`](../../bench/adapters/stay_pgdorm.py)

```python title="bench/adapters/stay_pgdorm.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._pool is not None
    out: list[str] = []
    for gid in ids:
        row = await self._pool.one(pg.select(Guest).where(Guest.guest_id == gid))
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

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **3 RTTs** · **319k** instr · 0.68 ms · [`scenarios/stay.rs`](../../bench/rust_seaorm/src/scenarios/stay.rs)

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

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **3 RTTs** · **1.5M** instr · 1.59 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/stay_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **1.5M** instr · 1.72 ms · [`sqlmodel_adapter.py`](../../bench/adapters/stay_sqlmodel.py)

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

**Django ORM** `6.1.3` (psycopg3) · **1 RTT** · **947k** instr · 0.83 ms · [`django_adapter.py`](../../bench/adapters/stay_django.py)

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
| [← 13 · Escalation Chain](workflow-escalation.md) | [11 · Identity Map Reads →](identity-map-read.md) |
<!-- /dorm:nav -->
