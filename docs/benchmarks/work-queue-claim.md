# 16 · SKIP LOCKED Job Queue Claim (`work_queue_claim`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 8 · Transactions, Locks & Queue](../story/08_transactions_locks_queue.md)

Atomically claim the next **10 pending tasks** from a 500-row PostgreSQL job queue (`queue_name = 'housekeeping'`, `state_code = 0`), marking them claimed by `worker-1` and returning `(job_task_id, payload)` safely under concurrent workers. `pgdorm` composes a single **1-RTT writable CTE** (`WITH next_tasks AS (SELECT ... FOR UPDATE SKIP LOCKED) UPDATE job_task FROM next_tasks ... RETURNING`) with zero client-held lock window between statements. Peer ORMs execute a multi-statement `BEGIN` → `SELECT ... FOR UPDATE SKIP LOCKED` → empty check → `UPDATE ... WHERE id IN (...)` → `COMMIT` across **4–6 RTTs**.

## Chart & metrics

![SKIP LOCKED job queue claim benchmark chart](../assets/art/diagrams/bench-work-queue.svg)

<!-- dorm:bench work_queue_claim -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **5.3M** (3.0M + 2.3M) | 18.7 KiB | 0.16 ms | 114 B / 579 B | 1.71 ms |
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
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 15 · Rich Types Codec](rich-types-codec.md) | [17 · Check-In Workflow →](workflow-checkin.md) |
<!-- /dorm:nav -->
