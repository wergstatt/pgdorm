# 14 · Multi-Tenant RLS Request (`rls_tenant_query`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 14 · Lisbon Can't See Porto](../story/14_multitenancy_rls.md)

Switch to a `NOBYPASSRLS` PostgreSQL role and tenant context (`app.tenant_id`), read all rows visible under PostgreSQL `FORCE ROW LEVEL SECURITY` (**no** `WHERE tenant_id = …` clause — the database policy enforces isolation), update one item's balance with `RETURNING`, and commit. `pgdorm` fuses `BEGIN`, both transaction-scoped `set_config(..., true)` calls (designed for PgBouncer transaction pooling; measured here on direct PostgreSQL), the `SELECT`, the `UPDATE … RETURNING`, and `COMMIT` into **<!-- dorm:benchval rls_tenant_query.pgdorm.rtts -->1<!-- /dorm:benchval --> single round trip**. Peers require **<!-- dorm:benchval rls_tenant_query.peers.rtts_range -->5–7<!-- /dorm:benchval --> RTTs** per request.

## Chart & metrics

![Multi-tenant RLS request wire RTTs chart](../assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **6.3M** (4.2M + 2.1M) | 0.11 ms | 285 B / 1.8 KiB | 1.68 ms |
| Iceaxe | **5** | **5.7M** (1.8M + 3.9M) | 0.12 ms | 239 B / 1.7 KiB | 3.15 ms |
| SQLModel | **5** | **10.3M** (6.2M + 4.0M) | 0.11 ms | 287 B / 1.7 KiB | 4.13 ms |
| SQLAlchemy 2 | **5** | **10.3M** (6.0M + 4.3M) | 0.12 ms | 287 B / 1.7 KiB | 4.22 ms |
| Django ORM | **6** | **9.0M** (4.0M + 5.0M) | 0.12 ms | 686 B / 1.8 KiB | 4.00 ms |
| Oxyde | **6** | **11.6M** (2.9M + 8.7M) | 0.10 ms | 229 B / 1.8 KiB | 2.80 ms |
| SeaORM (Rust) | **7** | **5.4M** (871k + 4.6M) | 0.11 ms | 269 B / 1.8 KiB | 2.07 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Tenant isolation with zero extra round trips**
>
> Many teams avoid PostgreSQL Row-Level Security because issuing `BEGIN`, `SET LOCAL ROLE`, `SET LOCAL app.tenant_id`, the actual queries, and `COMMIT` sequentially multiplies request latency. `pool.transaction(pgd.TxOptions(local_settings=...))` + `tx.pipeline(commit=True)` pipelines every `set_config(..., true)` alongside your statements and `COMMIT` in one network turnaround.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code rls_tenant_query -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **4.2M** instr · 1.68 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def rls_tenant_request(
    self, tenant_id: str, target_code: str, delta: Decimal
) -> tuple[int, Decimal]:
    assert self._pool is not None
    # BEGIN + set_config(role, tenant) + SELECT (RLS-filtered) + UPDATE + COMMIT in 1 RTT.
    async with (
        self._pool.transaction(
            pgd.TxOptions(local_settings={"app.tenant_id": tenant_id}),
            role=pgd.Role(RLS_ROLE),
        ) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_rows = pipe.add(
            pgd.select(FrontDeskNote).order_by(FrontDeskNote.front_desk_note_id.asc())
        )
        h_upd = pipe.add(
            pgd.update(FrontDeskNote)
            .set(balance=FrontDeskNote.balance + delta)
            .where(FrontDeskNote.code == target_code)
            .returning(FrontDeskNote.balance)
        )
    (new_bal,) = h_upd.one()
    return len(h_rows.all()), Decimal(new_bal)
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **7 RTTs** · **871k** instr · 2.07 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

```rust title="bench/rust_seaorm/src/scenarios/core.rs"
pub async fn rls_tenant_request(
    db: &DatabaseConnection,
    tenant_id: &str,
    target_code: &str,
    delta: Decimal,
) -> Result<(usize, Decimal), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let set_stmt = Query::select()
        .expr(Func::cust("set_config").args(["role".into(), RLS_ROLE.into(), true.into()]))
        .expr(Func::cust("set_config").args(["app.tenant_id".into(), tenant_id.into(), true.into()]))
        .to_owned();
    txn.execute(DbBackend::Postgres.build(&set_stmt))
        .await
        .map_err(|e| e.to_string())?;
    let rows = front_desk_note::Entity::find()
        .order_by_asc(front_desk_note::Column::FrontDeskNoteId)
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?;
    let updated = front_desk_note::Entity::update_many()
        .col_expr(
            front_desk_note::Column::Balance,
            Expr::col(front_desk_note::Column::Balance).add(delta),
        )
        .filter(front_desk_note::Column::Code.eq(target_code))
        .exec_with_returning(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    let new_bal = updated
        .into_iter()
        .next()
        .ok_or_else(|| format!("RLS update matched no row for code={target_code}"))?
        .balance;
    Ok((rows.len(), new_bal))
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **6 RTTs** · **2.9M** instr · 2.80 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

```python title="bench/adapters/oxyde_adapter.py"
async def rls_tenant_request(
    self, tenant_id: str, target_code: str, delta: Decimal
) -> tuple[int, Decimal]:
    async with atomic():
        await execute_raw(
            "SELECT set_config('role', $1, true), set_config('app.tenant_id', $2, true)",
            [RLS_ROLE, tenant_id],
        )
        rows = await OxTenantItem.objects.order_by("front_desk_note_id").all()
        updated = await OxTenantItem.objects.filter(code=target_code).update(
            balance=F("balance") + delta, returning=True
        )
    return len(rows), Decimal(updated[0].balance)
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **5 RTTs** · **1.8M** instr · 3.15 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

```python title="bench/adapters/iceaxe_adapter.py"
async def rls_tenant_request(
    self, tenant_id: str, target_code: str, delta: Decimal
) -> tuple[int, Decimal]:
    assert self._conn is not None
    async with self._conn.transaction():
        await self._conn.conn.execute(
            "SELECT set_config('role', $1, true), set_config('app.tenant_id', $2, true)",
            RLS_ROLE,
            tenant_id,
        )
        rows = await self._conn.exec(
            select(_IxTenantItem).order_by(_IxTenantItem.front_desk_note_id)
        )
        target = next(r for r in rows if r.code == target_code)
        target.balance = target.balance + delta
        await self._conn.update([target])
    return len(rows), Decimal(target.balance)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **5 RTTs** · **6.0M** instr · 4.22 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def rls_tenant_request(
    self, tenant_id: str, target_code: str, delta: Decimal
) -> tuple[int, Decimal]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        await s.execute(
            select(
                sa.func.set_config("role", RLS_ROLE, True),
                sa.func.set_config("app.tenant_id", tenant_id, True),
            )
        )
        rows = (
            await s.scalars(select(_TenantItem).order_by(_TenantItem.front_desk_note_id))
        ).all()
        new_bal = await s.scalar(
            sa.update(_TenantItem)
            .where(_TenantItem.code == target_code)
            .values(balance=_TenantItem.balance + delta)
            .returning(_TenantItem.balance)
        )
    assert new_bal is not None
    return len(rows), Decimal(new_bal)
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **6.2M** instr · 4.13 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def rls_tenant_request(
    self, tenant_id: str, target_code: str, delta: Decimal
) -> tuple[int, Decimal]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        await s.execute(
            sa.select(
                sa.func.set_config("role", RLS_ROLE, True),
                sa.func.set_config("app.tenant_id", tenant_id, True),
            )
        )
        rows = (
            await s.exec(select(_SMTenantItem).order_by(col(_SMTenantItem.front_desk_note_id)))
        ).all()
        new_bal = await s.scalar(
            sa.update(_SMTenantItem)
            .where(col(_SMTenantItem.code) == target_code)
            .values(balance=col(_SMTenantItem.balance) + delta)
            .returning(col(_SMTenantItem.balance))
        )
    assert new_bal is not None
    return len(rows), Decimal(new_bal)
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **6 RTTs** · **4.0M** instr · 4.00 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def rls_tenant_request(
    self, tenant_id: str, target_code: str, delta: Decimal
) -> tuple[int, Decimal]:
    assert self._TenantItem is not None
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                "SELECT set_config('role', %s, true), set_config('app.tenant_id', %s, true)",
                [RLS_ROLE, tenant_id],
            )
        rows = list(self._TenantItem.objects.order_by("front_desk_note_id"))
        self._TenantItem.objects.filter(code=target_code).update(balance=F("balance") + delta)
        updated: Any = self._TenantItem.objects.get(code=target_code)
    return len(rows), Decimal(updated.balance)
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 13 · ON CONFLICT DO SELECT](get-or-create-batch.md) | [15 · Job Queue Claim →](work-queue-claim.md) |
<!-- /dorm:nav -->
