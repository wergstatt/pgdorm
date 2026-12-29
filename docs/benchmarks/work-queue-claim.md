# 16 · SKIP LOCKED Job Queue Claim (`work_queue_claim`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 8 · Transactions, Locks & Queue](../story/08_transactions_locks_queue.md)

Atomically claim the next **10 pending tasks** from a 500-row PostgreSQL job queue (`queue_name = 'housekeeping'`, `state_code = 0`), marking them claimed by `worker-1` and returning `(job_task_id, payload)` safely under concurrent workers. `pgdorm` composes a single **1-RTT writable CTE** (`WITH next_tasks AS (SELECT ... FOR UPDATE SKIP LOCKED) UPDATE job_task FROM next_tasks ... RETURNING`) with zero client-held lock window between statements. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` express the same **1-RTT** writable CTE in typed SQLAlchemy Core (`3.1M–6.4M` total instr), while `Iceaxe` (`4` RTTs), `Django ORM` (`4` RTTs), and `Oxyde` (`5` RTTs — note `Oxyde` `0.9.0` lacks a `SKIP LOCKED` Python ORM API and retains a pre-existing `execute_raw` fallback) execute a multi-statement `BEGIN` → `SELECT ... FOR UPDATE SKIP LOCKED` → `UPDATE` → `COMMIT` loop.

## Chart & metrics

![SKIP LOCKED job queue claim benchmark chart](../assets/art/diagrams/bench-work-queue.svg)

<!-- dorm:bench work_queue_claim -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **3.1M** (854k + 2.3M) | 273.4 KiB | 0.15 ms | 112 B / 516 B | 1.33 ms |
| SQLModel | **1** | **4.7M** (2.2M + 2.5M) | 286.5 KiB | 0.16 ms | 112 B / 516 B | 2.13 ms |
| SQLAlchemy 2 | **1** | **5.3M** (2.2M + 3.1M) | 285.5 KiB | 0.14 ms | 112 B / 516 B | 2.01 ms |
| **pgdorm** | **1** | **5.5M** (3.0M + 2.4M) | 18.7 KiB | 0.15 ms | 114 B / 579 B | 1.73 ms |
| Iceaxe | **4** | **5.7M** (1.8M + 3.8M) | 265.5 KiB | 0.16 ms | 321 B / 577 B | 2.28 ms |
| Django ORM | **4** | **6.8M** (2.5M + 4.3M) | 23.1 KiB | 0.17 ms | 655 B / 586 B | 3.16 ms |
| Oxyde | **5** | **6.4M** (2.1M + 4.4M) | 265.0 KiB | 0.16 ms | 294 B / 1.2 KiB | 2.45 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why writable CTEs collapse job-queue lock hold times**
>
> In a traditional ORM job worker (`Iceaxe`, `Django ORM`, `Oxyde`), row locks acquired by `SELECT ... FOR UPDATE SKIP LOCKED` remain held across network round trips while the client parses IDs and sends a second `UPDATE` plus `COMMIT`. Fusing selection and update into a single typed `pgd.with_(next_tasks, query=pgd.update(...).from_(next_tasks).returning(...))` executes atomically in **1 RTT**, tying for the **lowest PostgreSQL server instructions (`2.3M`)** and achieving the **lowest Peak Python heap (`18.8 KiB` vs `23.0–286.4 KiB`)** across all 7 ORMs.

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
