# 16 · SKIP LOCKED Job Queue Claim (`work_queue_claim`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 8 · Transactions, Locks & Queue](../story/08_transactions_locks_queue.md)

Atomically claim the next **10 pending tasks** from a 500-row PostgreSQL job queue (`queue_name = 'housekeeping'`, `state_code = 0`), marking them claimed by `worker-1` and returning `(job_task_id, payload)` safely under concurrent workers. `pgdorm` composes a single **1-RTT writable CTE** (`WITH next_tasks AS (SELECT ... FOR UPDATE SKIP LOCKED) UPDATE job_task FROM next_tasks ... RETURNING`) with zero client-held lock window between statements. Peer ORMs execute a multi-statement `BEGIN` → `SELECT ... FOR UPDATE SKIP LOCKED` → empty check → `UPDATE ... WHERE id IN (...)` → `COMMIT` across **4–6 RTTs**.

## Chart & metrics

![SKIP LOCKED job queue claim benchmark chart](../assets/art/diagrams/bench-work-queue.svg)

<!-- dorm:bench work_queue_claim -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **5.5M** (3.0M + 2.5M) | 18.6 KiB | 0.14 ms | 114 B / 579 B | 1.68 ms |
| Iceaxe | **4** | **5.6M** (1.9M + 3.8M) | 265.5 KiB | 0.15 ms | 321 B / 577 B | 2.49 ms |
| Django ORM | **4** | **7.7M** (3.0M + 4.7M) | 25.5 KiB | 0.21 ms | 461 B / 898 B | 3.38 ms |
| SQLAlchemy 2 | **4** | **9.0M** (4.3M + 4.7M) | 299.0 KiB | 0.17 ms | 327 B / 767 B | 3.75 ms |
| SQLModel | **4** | **9.5M** (4.3M + 5.1M) | 299.7 KiB | 0.17 ms | 327 B / 767 B | 3.86 ms |
| Oxyde | **5** | **6.7M** (2.1M + 4.6M) | 265.0 KiB | 0.17 ms | 294 B / 1.2 KiB | 3.30 ms |
| SeaORM (Rust) | **6** | **5.5M** (843k + 4.6M) | 0 B | 0.12 ms | 303 B / 1.7 KiB | 2.31 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why writable CTEs collapse job-queue lock hold times**
>
> In a traditional ORM job worker, row locks acquired by `SELECT ... FOR UPDATE SKIP LOCKED` remain held across network round trips while the client parses IDs and sends a second `UPDATE` plus `COMMIT`. Fusing selection and update into a single typed `pgd.with_(next_tasks, query=pgd.update(...).from_(next_tasks).returning(...))` executes atomically in **1 RTT**, slashing contention and retiring the **lowest PostgreSQL server instructions of all 7 ORMs**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code work_queue_claim -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **3.0M** instr · 1.68 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
async def claim_job_batch(
    self, queue_name: str, worker_id: str, limit: int
) -> list[tuple[int, str]]:
    assert self._pool is not None
    next_tasks = pgd.cte(
        "next_tasks",
        pgd.select(JobTask)
        .columns(JobTask.job_task_id)
        .where((JobTask.queue_name == queue_name) & (JobTask.state_code == 0))
        .order_by(JobTask.job_task_id.asc())
        .limit(limit)
        .for_update(skip_locked=True),
    )
    stmt = pgd.with_(
        next_tasks,
        query=pgd.update(JobTask)
        .from_(next_tasks)
        .set(claimed_by=worker_id, state_code=1)
        .where(JobTask.job_task_id == next_tasks[JobTask.job_task_id])
        .returning(JobTask.job_task_id, JobTask.payload),
    )
    rows = await self._pool.all(stmt)
    return [(int(tid), str(p)) for tid, p in rows]
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **843k** instr · 2.31 ms · [`scenarios/pg_native.rs`](../../bench/rust_seaorm/src/scenarios/pg_native.rs)

```rust title="bench/rust_seaorm/src/scenarios/pg_native.rs"
pub async fn claim_job_batch(
    db: &DatabaseConnection,
    queue_name: &str,
    worker_id: &str,
    limit: u64,
) -> Result<Vec<(i64, String)>, String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let candidates = job_task::Entity::find()
        .filter(job_task::Column::QueueName.eq(queue_name))
        .filter(job_task::Column::StateCode.eq(0))
        .order_by_asc(job_task::Column::JobTaskId)
        .limit(limit)
        .lock_with_behavior(LockType::Update, LockBehavior::SkipLocked)
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?;
    if candidates.is_empty() {
        txn.commit().await.map_err(|e| e.to_string())?;
        return Ok(Vec::new());
    }
    let ids: Vec<i64> = candidates.iter().map(|t| t.job_task_id).collect();
    let updated = job_task::Entity::update_many()
        .col_expr(job_task::Column::ClaimedBy, Expr::value(worker_id))
        .col_expr(job_task::Column::StateCode, Expr::value(1))
        .filter(job_task::Column::JobTaskId.is_in(ids))
        .exec_with_returning(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(updated.into_iter().map(|t| (t.job_task_id, t.payload)).collect())
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **5 RTTs** · **2.1M** instr · 3.30 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

```python title="bench/adapters/pg_native_oxyde.py"
async def claim_job_batch(
    self, queue_name: str, worker_id: str, limit: int
) -> list[tuple[int, str]]:
    async with atomic():
        id_rows = await execute_raw(
            "SELECT job_task_id FROM job_task "
            "WHERE queue_name = $1 AND state_code = 0 "
            "ORDER BY job_task_id LIMIT $2 FOR UPDATE SKIP LOCKED",
            [queue_name, limit],
        )
        if not id_rows:
            return []
        ids = [int(r["job_task_id"]) for r in id_rows]
        updated = await OxJobTask.objects.filter(job_task_id__in=ids).update(
            claimed_by=worker_id, state_code=1, returning=True
        )
    return [(int(t.job_task_id), str(t.payload)) for t in updated if t.job_task_id is not None]
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **4 RTTs** · **1.9M** instr · 2.49 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

```python title="bench/adapters/pg_native_iceaxe.py"
async def claim_job_batch(
    self, queue_name: str, worker_id: str, limit: int
) -> list[tuple[int, str]]:
    assert self._conn is not None
    async with self._conn.transaction():
        rows = await self._conn.exec(
            select((IxJobTask.job_task_id, IxJobTask.payload))
            .where(IxJobTask.queue_name == queue_name, IxJobTask.state_code == 0)
            .order_by(IxJobTask.job_task_id)
            .limit(limit)
            .for_update(skip_locked=True)
        )
        if not rows:
            return []
        ids = [int(tid or 0) for tid, _ in rows]
        await self._conn.exec(
            update(IxJobTask)
            .set(IxJobTask.claimed_by, worker_id)
            .set(IxJobTask.state_code, 1)
            .where(IxJobTask.job_task_id.in_(ids))
        )
    return [(int(tid or 0), str(payload)) for tid, payload in rows]
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **4.3M** instr · 3.75 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

```python title="bench/adapters/pg_native_sa.py"
async def claim_job_batch(
    self, queue_name: str, worker_id: str, limit: int
) -> list[tuple[int, str]]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        ids = list(
            (
                await s.scalars(
                    select(SaJobTask.job_task_id)
                    .where(SaJobTask.queue_name == queue_name, SaJobTask.state_code == 0)
                    .order_by(SaJobTask.job_task_id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
        )
        if not ids:
            return []
        rows = (
            await s.execute(
                update(SaJobTask)
                .where(SaJobTask.job_task_id.in_(ids))
                .values(claimed_by=worker_id, state_code=1)
                .returning(SaJobTask.job_task_id, SaJobTask.payload)
            )
        ).all()
    return [(int(tid), str(p)) for tid, p in rows]
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **4.3M** instr · 3.86 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

```python title="bench/adapters/pg_native_sqlmodel.py"
async def claim_job_batch(
    self, queue_name: str, worker_id: str, limit: int
) -> list[tuple[int, str]]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        ids = list(
            (
                await s.exec(
                    select(SmJobTask.job_task_id)
                    .where(
                        col(SmJobTask.queue_name) == queue_name,
                        col(SmJobTask.state_code) == 0,
                    )
                    .order_by(col(SmJobTask.job_task_id))
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
        )
        if not ids:
            return []
        rows = (
            await s.execute(
                update(SmJobTask)
                .where(col(SmJobTask.job_task_id).in_(ids))
                .values(claimed_by=worker_id, state_code=1)
                .returning(col(SmJobTask.job_task_id), col(SmJobTask.payload))
            )
        ).all()
    return [(int(tid), str(p)) for tid, p in rows]
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **4 RTTs** · **3.0M** instr · 3.38 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def claim_job_batch(
    self, queue_name: str, worker_id: str, limit: int
) -> list[tuple[int, str]]:
    task_m, _, _ = build_django_native_models()
    with transaction.atomic():
        claimed = list(
            task_m.objects.select_for_update(skip_locked=True)
            .filter(queue_name=queue_name, state_code=0)
            .order_by("job_task_id")[:limit]
        )
        if not claimed:
            return []
        ids = [t.job_task_id for t in claimed]
        task_m.objects.filter(job_task_id__in=ids).update(claimed_by=worker_id, state_code=1)
    return [(int(t.job_task_id), str(t.payload)) for t in claimed]
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 14 · Multi-Tenant RLS](rls-tenant-query.md) | [16 · Check-In Workflow →](workflow-checkin.md) |
<!-- /dorm:nav -->
