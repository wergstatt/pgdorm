# 1 · Multi-Statement Transaction (`pipeline_tx`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Insert **1 booking + 3 child charges + commit** atomically inside a single database transaction. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pgd.fn.currval()`, and `COMMIT` into **1 single wire round trip** via `tx.pipeline(commit=True)`. We benchmark **both** ad-hoc AST compilation per call and compile-once `pgd.prepare()` templates.

## Chart & metrics

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **3.0M** (1.0M + 2.0M) | 0.12 ms | 339 B / 56 B | 1.53 ms (IQR 0.21) |
| SQLModel | **1** | **3.4M** (1.3M + 2.1M) | 0.10 ms | 339 B / 56 B | 2.00 ms (IQR 0.11) |
| SQLAlchemy 2 | **1** | **3.5M** (1.4M + 2.1M) | 0.12 ms | 339 B / 56 B | 2.18 ms (IQR 0.44) |
| **pgdorm** | **1** | **7.2M** (4.7M + 2.4M) | 0.34 ms | 442 B / 1.1 KiB | 2.77 ms (IQR 0.65) |
| Iceaxe | **4** | **5.3M** (2.1M + 3.3M) | 0.12 ms | 479 B / 207 B | 2.60 ms (IQR 14.03) |
| Django ORM | **4** | **6.2M** (2.4M + 3.9M) | 0.05 ms | 729 B / 240 B | 2.99 ms (IQR 1.08) |
| Oxyde | **6** | **6.3M** (2.3M + 4.0M) | 0.09 ms | 545 B / 429 B | 2.73 ms (IQR 0.16) |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why RTTs dominate once you leave localhost**
>
> Every ORM above ran against local Docker, where 4 extra round trips cost under a millisecond. On a networked deployment, `RTTs × your DB ping` sets the network latency floor delta: at a **2 ms** ping, `1 RTT` adds **2 ms** while `4–6 RTTs` (`Iceaxe`, `Django ORM`, `Oxyde`) add **8–12 ms** before PostgreSQL executes a single byte. Keep the client-side cost in view too: on tiny sub-millisecond localhost transactions, per-call client overhead can outweigh 1–2 extra RTTs, so measure on your actual network path to confirm the crossover.
>
> Note the client CPU trade-off on `0 ms` localhost: `pgdorm`'s pure-Python pipeline execution (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` ad-hoc / `<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->4.7M<!-- /dorm:benchval -->` prepared client instructions) retires more client instructions than sync Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`), Cython `Iceaxe`, or hand-assembled `AUTOCOMMIT` writable CTEs in `SQLDataclass`/`SQLAlchemy 2`/`SQLModel` (which also complete in `1` RTT at `2.9M–3.7M` total instructions). `pgdorm` holds **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->1–6<!-- /dorm:benchval -->` RTTs — winning decisively over multi-RTT peers (`Iceaxe`, `Django ORM`, `Oxyde`, `4–6` RTTs) as soon as network ping reaches `1 ms/RTT`, while preserving composable multi-statement `tx.pipeline(commit=True)` semantics (needed on [Workload 14](rls-tenant-query.md) and [Workloads 17–18](workflow-checkin.md)). Hoisting [`pgd.prepare()`](../guide/prepared-queries.md) keeps SQL templates pre-compiled at import time even when `prepared_statements=False` behind PgBouncer.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday pipeline_tx -->
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code pipeline_tx -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Benchmarks](index.md) | [2 · Bulk Insert →](bulk-insert.md) |
<!-- /dorm:nav -->
