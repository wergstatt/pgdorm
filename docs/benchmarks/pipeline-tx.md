# 1 · Multi-Statement Transaction (`pipeline_tx`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Insert **1 booking + 3 child charges + commit** atomically inside a single database transaction. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pgd.currval()`, and `COMMIT` into **1 single wire round trip** via `tx.pipeline(commit=True)`. We benchmark **both** ad-hoc AST compilation per call and compile-once `pgd.prepare()` templates.

## Chart & metrics

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **6.7M** (4.8M + 2.0M) | 0.32 ms | 442 B / 1.1 KiB | 2.68 ms (IQR 0.94) |
| Iceaxe | **4** | **5.3M** (2.1M + 3.3M) | 0.11 ms | 479 B / 207 B | 2.56 ms (IQR 0.42) |
| SQLDataclass | **4** | **5.4M** (2.2M + 3.2M) | 0.12 ms | 483 B / 150 B | 2.98 ms (IQR 0.79) |
| Django ORM | **4** | **6.1M** (2.4M + 3.7M) | 0.06 ms | 589 B / 220 B | 2.92 ms (IQR 0.29) |
| SQLAlchemy 2 | **4** | **7.3M** (3.8M + 3.4M) | 0.11 ms | 395 B / 201 B | 3.24 ms (IQR 0.37) |
| SQLModel | **4** | **8.0M** (4.4M + 3.6M) | 0.12 ms | 395 B / 201 B | 3.51 ms (IQR 0.37) |
| Oxyde | **6** | **6.2M** (2.3M + 3.9M) | 0.08 ms | 545 B / 429 B | 2.51 ms (IQR 0.26) |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why RTTs dominate once you leave localhost**
>
> Every ORM above ran against local Docker, where 4 extra round trips cost under a millisecond. On a networked deployment, `RTTs × your DB ping` sets the network latency floor delta: at a **2 ms** ping, `1 RTT` adds **2 ms** while `4–6 RTTs` add **8–12 ms** before PostgreSQL executes a single byte. Keep the client-side cost in view too: on tiny sub-millisecond localhost transactions, per-call client overhead can outweigh 1–2 extra RTTs, so measure on your actual network path to confirm the crossover.
>
> Note the client CPU trade-off on `0 ms` localhost: `pgdorm`'s pure-Python pipeline execution (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` ad-hoc / `<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->4.8M<!-- /dorm:benchval -->` prepared client instructions) retires more client instructions than sync Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`) or Cython `Iceaxe`, yet holds **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs — winning across every contender as soon as network ping reaches `1 ms/RTT`. Hoisting [`pgd.prepare()`](../guide/prepared-queries.md) keeps SQL templates pre-compiled at import time even when `prepared_statements=False` behind PgBouncer.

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
