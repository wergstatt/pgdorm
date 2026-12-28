# 16 · SKIP LOCKED Job Queue Claim (`work_queue_claim`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 8 · Transactions, Locks & Queue](../story/08_transactions_locks_queue.md)

Atomically claim the next **10 pending tasks** from a 500-row PostgreSQL job queue (`queue_name = 'housekeeping'`, `state_code = 0`), marking them claimed by `worker-1` and returning `(job_task_id, payload)` safely under concurrent workers. `pgdorm` composes a single **1-RTT writable CTE** (`WITH next_tasks AS (SELECT ... FOR UPDATE SKIP LOCKED) UPDATE job_task FROM next_tasks ... RETURNING`) with zero client-held lock window between statements. Peer ORMs execute a multi-statement `BEGIN` → `SELECT ... FOR UPDATE SKIP LOCKED` → empty check → `UPDATE ... WHERE id IN (...)` → `COMMIT` across **4–6 RTTs**.

## Chart & metrics

![SKIP LOCKED job queue claim benchmark chart](../assets/art/diagrams/bench-work-queue.svg)

<!-- dorm:bench work_queue_claim -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **6.1M** (3.0M + 3.1M) | 18.8 KiB | 0.18 ms | 114 B / 579 B | 1.63 ms |
| Iceaxe | **4** | **5.5M** (1.8M + 3.6M) | 265.5 KiB | 0.17 ms | 321 B / 577 B | 2.18 ms |
| SQLDataclass | **4** | **6.8M** (3.1M + 3.7M) | 288.8 KiB | 0.15 ms | 327 B / 767 B | 2.91 ms |
| Django ORM | **4** | **7.4M** (2.9M + 4.5M) | 25.5 KiB | 0.17 ms | 461 B / 898 B | 2.96 ms |
| SQLModel | **4** | **8.4M** (4.4M + 4.0M) | 299.6 KiB | 0.21 ms | 327 B / 767 B | 3.45 ms |
| SQLAlchemy 2 | **4** | **8.5M** (4.6M + 3.8M) | 299.1 KiB | 0.16 ms | 327 B / 767 B | 3.15 ms |
| Oxyde | **5** | **6.4M** (2.0M + 4.4M) | 265.0 KiB | 0.18 ms | 294 B / 1.2 KiB | 2.63 ms |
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

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **1 RTT** · **3.0M** instr · 1.63 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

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

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **4 RTTs** · **3.1M** instr · 2.91 ms · [`pg_native_sqldataclass.py`](../../bench/adapters/pg_native_sqldataclass.py)

```python title="bench/adapters/pg_native_sqldataclass.py"
async def claim_job_batch(
    self, queue_name: str, worker_id: str, limit: int
) -> list[tuple[int, str]]:
    assert self._engine is not None
    tj = SdcJobTask.__table__
    async with self._engine.begin() as conn:
        ids = list(
            (
                await conn.scalars(
                    select(tj.c.job_task_id)
                    .where(tj.c.queue_name == queue_name, tj.c.state_code == 0)
                    .order_by(tj.c.job_task_id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
        )
        if not ids:
            return []
        rows = (
            await conn.execute(
                update(tj)
                .where(tj.c.job_task_id.in_(ids))
                .values(claimed_by=worker_id, state_code=1)
                .returning(tj.c.job_task_id, tj.c.payload)
            )
        ).all()
    return [(int(tid), str(p)) for tid, p in rows]
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **5 RTTs** · **2.0M** instr · 2.63 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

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

**Iceaxe** `0.18.0` (asyncpg + Cython) · **4 RTTs** · **1.8M** instr · 2.18 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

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

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **4.6M** instr · 3.15 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **4.4M** instr · 3.45 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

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

**Django ORM** `6.1.4` (psycopg3) · **4 RTTs** · **2.9M** instr · 2.96 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def claim_job_batch(
    self, queue_name: str, worker_id: str, limit: int
) -> list[tuple[int, str]]:
    task_m, _, _, _ = build_django_native_models()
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
| [← 15 · Rich Types Codec](rich-types-codec.md) | [17 · Check-In Workflow →](workflow-checkin.md) |
<!-- /dorm:nav -->
