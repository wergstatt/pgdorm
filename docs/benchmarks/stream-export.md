# 19 · Streaming Large Export (`stream_export`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Stream **100,000 rows** from PostgreSQL in bounded memory, aggregating row count, distinct categories, and `Decimal` total without retaining rows in Python, while recording **time-to-first-batch** (`first_batch_ms`). Each ORM is measured at both `batch_size=1,000` and `batch_size=10,000` (publishing the faster batch size while showing `Peak Py @ 1k` alongside it). ORMs without a real server-side cursor or chunked streaming API (`Iceaxe`, `Oxyde`) are marked **not available** rather than faking streaming with manual `OFFSET`/`LIMIT` pagination.

## Chart & metrics

![Streaming large export benchmark chart](../assets/art/diagrams/bench-stream-export.svg)

<!-- dorm:bench stream_export -->
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Bounded heap & honest trade-off at `batch_size=1,000`**
>
> `pgdorm.Pool.stream()` uses libpq's chunked wire streaming (`PQsetChunkedRowsMode`) directly into slotted `DoorEvent` instances — completing a 100,000-row export in **1 single wire RTT** without per-chunk `DECLARE CURSOR` / `FETCH` round trips (unlike `SQLAlchemy`, `SQLModel`, `SQLDataclass`, and `Django ORM`, which pay `6–7+` RTTs).
>
> Be transparent about memory at small batch sizes: at `batch_size=1,000`, `Django ORM`'s `.iterator(chunk_size=1000)` keeps a smaller Python heap than `pgdorm` (see the `Peak Py @ 1k` column above), whereas `pgdorm` cuts total CPU instructions and eliminates server-cursor round trips across the full 100,000-row stream.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code stream_export -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
<!-- /dorm:nav -->
