# 19 · Streaming Large Export (`stream_export`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Stream **100,000 rows** from PostgreSQL in bounded memory, aggregating row count, distinct categories, and `Decimal` total without retaining rows in Python, while recording **time-to-first-batch** (`first_batch_ms`). Each ORM is measured at both `batch_size=1,000` and `batch_size=10,000` (publishing the faster batch size while showing `Peak Py @ 1k` alongside it). ORMs without a real server-side cursor or chunked streaming API (`Iceaxe`, `Oxyde`) are marked **not available** rather than faking streaming with manual `OFFSET`/`LIMIT` pagination.

## Chart & metrics

![Streaming large export benchmark chart](../assets/art/diagrams/bench-stream-export.svg)

<!-- dorm:bench stream_export -->
| ORM | Batch | 1st Batch | Instr (Client + PG) | Peak Py | Peak Py @ 1k | RTTs | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 1,000 | 3.96 ms | **2.82B** (2.29B + 531.1M) | 784.5 KiB | 784.5 KiB | **1** | 162.2 ms |
| SQLDataclass | 10,000 | 14.31 ms | **4.81B** (4.27B + 542.3M) | 11.05 MiB | 1.23 MiB | **24** | 322.6 ms |
| Django ORM | 10,000 | 36.66 ms | **5.44B** (4.43B + 1.01B) | 7.23 MiB | 757.6 KiB | **16** | 352.8 ms |
| SQLModel | 10,000 | 46.77 ms | **9.79B** (7.45B + 2.34B) | 34.15 MiB | 3.40 MiB | **24** | 721.3 ms |
| SQLAlchemy 2 | 10,000 | 51.73 ms | **11.02B** (6.62B + 4.40B) | 38.62 MiB | 3.84 MiB | **24** | 650.3 ms |
| Oxyde | — | — | *not available (no streaming cursor API)* | — | — | — | — |
| Iceaxe | — | — | *not available (no streaming cursor API)* | — | — | — | — |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Bounded heap & honest trade-off at `batch_size=1,000`**
>
> `pgdorm.Pool.stream()` uses libpq's chunked wire streaming (`PQsetChunkedRowsMode`) directly into slotted `DoorEvent` instances — completing a 100,000-row export in **1 single wire RTT** without per-chunk `DECLARE CURSOR` / `FETCH` round trips (unlike `SQLAlchemy`, `SQLModel`, `SQLDataclass`, and `Django ORM`, which pay `16–24` RTTs).
>
> Be transparent about memory at small batch sizes: at `batch_size=1,000`, `Django ORM`'s `.iterator(chunk_size=1000)` keeps a smaller Python heap than `pgdorm` (see the `Peak Py @ 1k` column above), whereas `pgdorm` cuts total CPU instructions and eliminates server-cursor round trips across the full 100,000-row stream.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code stream_export -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 15 · Rich Types Codec](rich-types-codec.md) | [16 · Job Queue Claim →](work-queue-claim.md) |
<!-- /dorm:nav -->
