# Benchmarks — What Specialization Buys

> [!NOTE]
> **An openly opinionated benchmark.** These seven workloads were chosen specifically to measure what focusing 100% on **PostgreSQL 18 + Python 3.14 + Rust** unlocks — wire pipelining, `UNNEST` / `= ANY($1)` plan stability, slotted binary hydration, zero-hydration wire JSON, 2-RTT graph loading, zero-copy Arrow/Polars streams, and 1-RTT temp staging with `MERGE … RETURNING`.
>
> **This is not a critique of SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee.** General-purpose ORMs make thoughtful, battle-tested trade-offs to support multiple databases, legacy Python versions, and decades of ecosystem plugins. Here we ask a narrower question: *if you commit to PostgreSQL 18 alone, how much work disappears?* And wherever `pgdorm` does *not* win, we report that openly too.

## How we measure (deterministic first, wall-clock second)

Wall-clock milliseconds fluctuate with background OS load, turbo boost, and Docker networking. Instead of leading with noisy timers, every benchmark runs each ORM in its **own isolated subprocess** (`bench/worker.py`) and leads with hardware and protocol-structural counters:

1. **Exact wire round trips (RTTs) & bytes** — counted objectively off the PostgreSQL v3 wire by a local TCP proxy (`bench/proxy.py`) that tallies frontend `Sync` (`S`) and `SimpleQuery` (`Q`) frames. We do **not** inject fake sleep delays: you see the exact RTT count and can multiply by your own database ping (`RTTs × ping`).
2. **Client CPU instructions retired & cycles** — read unprivileged via macOS `proc_pid_rusage(RUSAGE_INFO_V6)`, capturing **both** Python bytecode and native Rust/C extensions (`pgdorm-wire`, `asyncpg`, `psycopg_c`, SQLAlchemy Cython, Pydantic core). On our full run, instruction counts show **<1% IQR jitter**.
3. **Memory in a strictly separate pass** — `tracemalloc` slows Python allocations ~3×, so retained Python heap (`B/row`) and peak Python heap are always measured in a separate pass from CPU/time.
4. **SQL shape stability** — counted directly from `Parse` (`P`) and `Query` (`Q`) wire frames across 5 varying batch sizes and 5 varying `IN` / `= ANY($1)` list lengths.
5. **Localhost wall-clock time (`ms`)** — included as a secondary intuition column (median of 11 runs after 3 warmups).

### Fairness rules

- **Zero raw SQL strings in any ORM** — every peer uses its own fastest idiomatic ORM API (`insert().values()`, `bulk_create()`, `selectinload()`, `prefetch_related()`, `.values()`/`.dicts()`, `on_conflict()`). Every adapter is compact and auditable in [`bench/adapters/`](../../bench/adapters/__init__.py).
- **Correctness asserted on every iteration** — row counts, foreign keys, JSON schemas, Polars shapes, and sorted `(action, sku, old_rate, new_rate)` merge deltas are verified outside the measured window.
- **Native sync paths respected** — Django ORM (`CONN_MAX_AGE=None`, `psycopg` v3) and Peewee (`psycopg` v3) run directly without artificial `sync_to_async` thread-hop overhead.

### Environment & versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.14.5` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split-load · 50,000 Polars · 1,000u+1,000i merge · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-11-28T12:46:13+00:00` · rev `yzlxksqnnslr/127a1933a4bf`
<!-- /dorm:bench -->

---

## Executive summary

<!-- dorm:bench summary -->
| Scenario | Metric | `pgdorm` | Best Peer ORM | Median Peer | Ratio vs Best Peer |
| :--- | :--- | ---: | ---: | ---: | ---: |
| 1. Multi-Stmt Transaction | Wire RTTs | **1 RTT** | 4 RTTs (SQLAlchemy 2) | 4 RTTs | 4.0× |
| 2. Bulk Insert (10k) | Client CPU instr | **554.5M** | 714.8M (SQLModel) | 1.85B | 1.3× |
| 3. OLTP Read (10k) | Retained heap | **385 B/row** | 532 B/row (Piccolo ORM) | 926 B/row | 1.4× |
| 4. API JSON (2k) | Client CPU instr | **14.0M** | 81.7M (Django ORM) | 109.9M | 5.8× |
| 5. Split Load (200+2k) | Client CPU instr | **48.4M** | 112.0M (SQLAlchemy 2) | 129.8M | 2.3× |
| 6a. PG → Polars (50k) | Client CPU instr | **248.2M** | 1.45B (Django ORM) | 2.26B | 5.9× |
| 6b. Polars → PG (50k) | Client CPU instr | **257.4M** | 4.60B (SQLModel) | 10.11B | 17.9× |
| 7. Nightly Merge (2k) | Wire RTTs | **1 RTT** | 5 RTTs (SQLAlchemy 2) | 6 RTTs | 5.0× |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Honest findings & where `pgdorm` did *not* win:**
>
> - **Tiny 4-row transactions on 0 ms localhost (`pipeline_tx`):** Tortoise (`1.62M` instr), Peewee (`1.77M`), and Django (`2.10M`) all retired slightly *fewer* client CPU instructions than `pgdorm` (`2.24M`) on a 4-row checkout! Why? `pgdorm` compiled four fresh typed ASTs per call (without `pg.prepare()`) and crossed the PyO3/Tokio async boundary. The architectural win here is **wire RTTs (`1` vs `4–5`)**, which dominates as soon as your database sits across a network (>0.5 ms ping) — and highlights `pg.prepare()` as the right tool for hot micro-queries.
> - **Bulk insert SQL shapes (`bulk_insert`):** SQLAlchemy 2, SQLModel, and Tortoise also achieved `1` insert SQL shape across varied batch sizes thanks to `asyncpg`'s pipelined `executemany` (only Django, Peewee, and Piccolo emitted `5` distinct multi-row `VALUES` strings). However, **only `pgdorm`** stayed at `1` shape for `IN` / `= ANY($1)` lookups (`1` vs `5` for every peer), and still retired fewer CPU instructions (`554M` vs `715M+`) in `1` RTT.
> - **Native Arrow memory (`arrow_polars`):** `pgdorm`'s `9 KiB` peak Python heap reflects zero Python row allocation; Polars' Arrow column buffers still live in native Rust memory (counted outside `tracemalloc`, though still compact and GC-free).

---

## 1. Multi-Statement Transaction (`pipeline_tx`)

Insert **1 booking + 3 charges + commit** atomically. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pg.currval()`, and `COMMIT` into **1 single round trip** via `tx.pipeline(commit=True)` ([Chapter 10](../story/10_pipelining_prepared_stream.md)).

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM | Wire RTTs | Client CPU Instr | CPU Cycles | Wire Sent / Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 2.2M | 2.3M | 502 B / 495 B | 2.74 ms (±4.43) |
| Peewee | **4** | 1.8M | 2.0M | 745 B / 234 B | 2.70 ms (±0.88) |
| Django ORM | **4** | 2.1M | 2.4M | 568 B / 214 B | 4.85 ms (±3.01) |
| SQLAlchemy 2 | **4** | 3.4M | 4.3M | 395 B / 201 B | 6.36 ms (±2.38) |
| SQLModel | **4** | 3.9M | 5.0M | 395 B / 201 B | 3.88 ms (±4.05) |
| Tortoise ORM | **5** | 1.6M | 2.8M | 551 B / 322 B | 5.78 ms (±6.46) |
| Piccolo ORM | **5** | 2.3M | 2.1M | 465 B / 291 B | 2.79 ms (±0.70) |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why RTTs matter more than microseconds once you leave localhost**
>
> Every ORM above ran against Docker on localhost (~0.15 ms ping), where 4 extra round trips cost under 1 ms. Add `RTTs × your DB ping` for production: at a **2 ms** single-AZ RDS or PgBouncer ping, `1 RTT` adds **2 ms** while `4–5 RTTs` add **8–10 ms** — before PostgreSQL executes a single byte. At **5 ms** cross-AZ, `1 RTT` vs `5 RTTs` is a **20 ms** floor difference on every checkout.

---

## 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

Insert **10,000 rows** with mixed types (`TEXT`, `INT4`, `NUMERIC(12,2)`, `BOOLEAN`, `TIMESTAMPTZ`), then audit distinct SQL shapes sent across **5 varying batch sizes** (`10, 37, 100, 250, 500`) and **5 varying `IN` / `= ANY($1)` list sizes** (`3, 17, 50, 120, 300`). `pgdorm` compiles `insert_many()` to `UNNEST(...) WITH ORDINALITY` and `in_any()` to `= ANY($1)` ([Chapter 3](../story/03_bulk_insert_and_upsert.md)).

![Bulk insert CPU instructions and SQL plan shapes chart](../assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | CPU Instr | RTTs | Wire Sent | Insert Shapes | IN/ANY Shapes | Localhost ms |
| :--- | ---: | ---: | ---: | :---: | :---: | ---: |
| **pgdorm** | 554.5M | 1 | 528.5 KiB | 1 | 1 | 54.02 ms |
| SQLModel | 714.8M | 3 | 1.03 MiB | 1 | 5 | 89.05 ms |
| SQLAlchemy 2 | 719.4M | 3 | 1.03 MiB | 1 | 5 | 86.37 ms |
| Tortoise ORM | 1.23B | 13 | 1.02 MiB | 1 | 5 | 164.8 ms |
| Django ORM | 1.85B | 12 | 509.8 KiB | 5 | 5 | 168.9 ms |
| Peewee | 2.09B | 12 | 547.5 KiB | 5 | 5 | 200.9 ms |
| Piccolo ORM | 3.18B | 13 | 1007.9 KiB | 5 | 5 | 288.3 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why `1` SQL shape protects PostgreSQL's plan cache**
>
> Multi-row `VALUES ($1..$5), ($6..$10), ...` and variable-length `WHERE code IN ($1, ..., $N)` force PostgreSQL to parse, plan, and cache a fresh prepared statement for every distinct batch or list length — bloating connection memory and fracturing `pg_stat_statements`. With `UNNEST` and `= ANY($1)`, 3 items and 3,000 items hit **one** prepared statement and **one** round trip.

---

## 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

Hydrate **10,000 typed ORM model instances** in order. No pipelining, no Arrow, no wire shortcuts — pure binary decode from PostgreSQL into Python 3.14 `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | CPU Instr | Retained (B/row) | Peak Py Heap | RTTs | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 150.1M | 385 B | 3.68 MiB | 1 | 713.9 KiB | 15.58 ms |
| Django ORM | 406.1M | 535 B | 5.92 MiB | 1 | 770.8 KiB | 34.38 ms |
| Peewee | 481.9M | 926 B | 8.91 MiB | 1 | 741.5 KiB | 39.70 ms |
| SQLAlchemy 2 | 482.8M | 1831 B | 19.51 MiB | 3 | 714.0 KiB | 42.73 ms |
| SQLModel | 563.0M | 2076 B | 21.84 MiB | 3 | 714.0 KiB | 49.06 ms |
| Tortoise ORM | 669.4M | 553 B | 6.41 MiB | 2 | 714.1 KiB | 50.50 ms |
| Piccolo ORM | 708.6M | 532 B | 8.43 MiB | 2 | 714.1 KiB | 49.77 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why Tortoise and Piccolo show 2 RTTs for a single `SELECT`**
>
> Watching the raw PG v3 wire caught two real-world protocol costs you never see in SQL logs:
>
> - **SQLAlchemy 2 & SQLModel (`3 RTTs`)**: `AsyncSession` implicitly issues `BEGIN` before the first `SELECT` and `ROLLBACK` on session close unless explicitly placed in `AUTOCOMMIT` mode.
> - **Tortoise & Piccolo (`2 RTTs`)**: `asyncpg`'s connection pool issues `SELECT pg_advisory_unlock_all(); CLOSE ALL; UNLISTEN *; RESET ALL;` as a second round trip on every `pool.release()`.
> - **`pgdorm` (`1 RTT`)** tracks session dirtiness (transactions, temp tables, local settings) in Rust and skips redundant reset round trips when a connection is already clean.

---

## 4. API JSON Endpoint (`api_json`)

Query **2,000 rows** and return a verified UTF-8 JSON byte payload ready for an HTTP response. We show **both** `pgdorm`'s zero-hydration `pool.json()` ([Chapter 18](../story/18_web_api_and_telemetry.md)) **and** `pgdorm` hydrating `__slots__` models + Pydantic `TypeAdapter.dump_json()` so you can see both apples-to-apples hydration and the zero-hydration leap.

![API JSON endpoint CPU instructions chart](../assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | CPU Instr | Peak Py Heap | RTTs | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | 14.0M | 261.3 KiB | 1 | 142.8 KiB | 2.97 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 65.8M | 1004.6 KiB | 1 | 142.8 KiB | 9.97 ms |
| Django ORM | 81.7M | 1.80 MiB | 1 | 153.4 KiB | 11.12 ms |
| Peewee | 89.5M | 1.58 MiB | 1 | 147.6 KiB | 9.97 ms |
| Piccolo ORM | 94.3M | 1.68 MiB | 2 | 142.9 KiB | 11.01 ms |
| Tortoise ORM | 109.9M | 1.74 MiB | 2 | 142.9 KiB | 12.44 ms |
| SQLAlchemy 2 | 111.8M | 3.99 MiB | 3 | 142.8 KiB | 13.90 ms |
| SQLModel | 134.8M | 4.45 MiB | 3 | 142.8 KiB | 17.49 ms |
<!-- /dorm:bench -->

---

## 5. Parent + Children Graph Load (`split_load`)

Load **200 bookings + 2,000 charges** (10 charges per booking) without N+1 queries or Cartesian row duplication. `pgdorm` uses `pool.split_load()` (`= ANY($1)`, **2 RTTs**, [Chapter 5](../story/05_joins_and_folios.md)) against `selectinload()` (SQLAlchemy/SQLModel), `prefetch_related()` (Django/Tortoise), `prefetch()` (Peewee), and Piccolo's idiomatic 2-query `is_in()` load.

![Parent and children graph load CPU instructions and RTTs chart](../assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | CPU Instr | Wire RTTs | Peak Py Heap | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 48.4M | 2 | 1.00 MiB | 183.7 KiB | 5.70 ms |
| SQLAlchemy 2 | 112.0M | 4 | 4.43 MiB | 183.7 KiB | 14.67 ms |
| Peewee | 113.0M | 2 | 1.95 MiB | 142.7 KiB | 12.52 ms |
| Tortoise ORM | 114.5M | 4 | 1.09 MiB | 183.9 KiB | 13.34 ms |
| SQLModel | 129.8M | 4 | 4.91 MiB | 183.7 KiB | 17.28 ms |
| Django ORM | 145.2M | 2 | 2.23 MiB | 142.7 KiB | 15.06 ms |
| Piccolo ORM | 151.5M | 4 | 1.33 MiB | 183.9 KiB | 14.17 ms |
<!-- /dorm:bench -->

---

## 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

Export **50,000 rows** from PostgreSQL into a `polars.DataFrame`, and ingest **50,000 rows** from Polars back into PostgreSQL. `pgdorm` streams PostgreSQL `COPY BINARY` directly into and out of Apache Arrow RecordBatches (`__arrow_c_stream__`) without creating Python row objects ([Chapter 16](../story/16_arrow_polars_analytics.md)).

![PostgreSQL to Polars export and ingest CPU instructions chart](../assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Export Instr | Export Peak Py | Export ms | Ingest Instr | Wire Sent | Ingest ms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 248.2M | 9.0 KiB | 40.23 ms | 257.4M | 2.68 MiB | 76.13 ms |
| Django ORM | 1.45B | 31.46 MiB | 131.6 ms | 10.11B | 2.53 MiB | 855.4 ms |
| Piccolo ORM | 1.76B | 32.25 MiB | 126.8 ms | 16.98B | 4.92 MiB | 1533.3 ms |
| Peewee | 1.90B | 26.66 MiB | 159.2 ms | 11.45B | 2.76 MiB | 1102.0 ms |
| SQLAlchemy 2 | 2.26B | 31.16 MiB | 166.6 ms | 4.61B | 5.16 MiB | 511.6 ms |
| Tortoise ORM | 2.29B | 32.73 MiB | 160.9 ms | 7.05B | 5.16 MiB | 858.9 ms |
| SQLModel | 5.13B | 110.61 MiB | 473.2 ms | 4.60B | 5.16 MiB | 527.8 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why Polars ingest is 18×–66× fewer CPU instructions**
>
> Peer ORMs must convert 50,000 columnar Polars rows into 50,000 Python `dict`s or model instances, encode each parameter, and ship chunked multi-row `INSERT`s across the wire. `pgdorm`'s `copy_from_arrow()` reads the Arrow C Stream buffers directly inside Rust and streams binary `COPY FROM STDIN (FORMAT binary)` straight into PostgreSQL — peaking at **~7 KiB** of Python heap instead of 25–31 MiB.

---

## 7. Nightly Feed Merge (`staging_merge`)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, PostgreSQL 18 `MERGE … RETURNING merge_action(), sku, old.rate, new.rate`, and `COMMIT` into **1 single round trip** ([Chapter 13](../story/13_staging_and_merge_import.md)). Peer ORMs run their idiomatic transactional select → diff → bulk update/upsert/insert workflow.

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | Wire RTTs | CPU Instr | Peak Py Heap | Wire Sent / Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 108.8M | 1.04 MiB | 127.9 KiB / 107.8 KiB | 24.75 ms |
| SQLAlchemy 2 | **5** | 280.1M | 3.94 MiB | 259.7 KiB / 112.3 KiB | 51.73 ms |
| SQLModel | **5** | 289.2M | 4.15 MiB | 259.7 KiB / 112.3 KiB | 53.77 ms |
| Peewee | **6** | 591.5M | 3.36 MiB | 207.9 KiB / 82.0 KiB | 64.93 ms |
| Piccolo ORM | **6** | 654.7M | 2.66 MiB | 240.6 KiB / 141.8 KiB | 82.00 ms |
| Tortoise ORM | **7** | 719.1M | 3.86 MiB | 476.8 KiB / 147.6 KiB | 93.86 ms |
| Django ORM | **6** | 2.34B | 7.99 MiB | 297.3 KiB / 82.0 KiB | 226.1 ms |
<!-- /dorm:bench -->

---

## Beyond speed: PostgreSQL 18 capabilities

Performance is only half of what single-database specialization unlocks. Many of `pgdorm`'s core features are **first-class typed primitives** that general multi-database ORMs either cannot model or must drop down to raw SQL for:

| Capability | `pgdorm` (100% PG 18+) | General multi-DB Python ORMs |
| :--- | :--- | :--- |
| **1-RTT multi-statement pipelines** (`BEGIN` + DML + `currval` + `COMMIT`) | Native (`tx.pipeline(commit=True)`) | Sequential awaits (3–6+ RTTs) |
| **PG 18 `MERGE … RETURNING OLD/NEW` + `pg_temp` staging** | Native 1-RTT (`pipe.stage()` + `pg.merge()`) | Select + Python diff + bulk write, or raw SQL |
| **PG 18 `PRIMARY KEY (… WITHOUT OVERLAPS)`** | Native (`pg.TemporalPrimaryKey`) | Raw DDL / manual exclusion triggers |
| **PG 18 `VIRTUAL` generated columns & `uuidv7()`** | Native (`pg.generated(..., virtual=True)`, `pg.uuidv7()`) | Dialect-specific raw SQL or app-side UUIDs |
| **Zero-hydration wire JSON (`pool.json()`)** | Native (Rust + PG JSON stream) | Hydrate rows/dicts + Python serializer |
| **Zero-copy Arrow C Stream (`COPY BINARY` ↔ Polars/DuckDB)** | Native (`pool.arrow()`, `copy_from_arrow()`, `copy_to_arrow()`) | External connectors (`connectorx`/`adbc`) or Python row loops |
| **O(1) `pg_stat_statements` (`UNNEST` + `= ANY($1)`)** | Enforced by compiler | Varies; `IN (...)` typically emits N shapes |
| **Compile-time guardrails** (`JoinLintError`, `UnsafeDmlError`, zero raw SQL) | Enforced before wire | Opt-in linters or runtime surprises |
| **PgBouncer transaction-pooling hygiene** (`local_settings=`, `on_commit="drop"`) | Native, lint-enforced | Manual `SET LOCAL` & session care |

---

## Audit & reproduce it yourself

Every adapter, harness script, and raw measurement lives in [`bench/`](../../bench/README.md):

- **Adapters:** [`pgdorm`](../../bench/adapters/pgdorm_adapter.py) · [`SQLAlchemy 2`](../../bench/adapters/sqlalchemy_adapter.py) · [`SQLModel`](../../bench/adapters/sqlmodel_adapter.py) · [`Django ORM`](../../bench/adapters/django_adapter.py) · [`Tortoise ORM`](../../bench/adapters/tortoise_adapter.py) · [`Piccolo ORM`](../../bench/adapters/piccolo_adapter.py) · [`Peewee`](../../bench/adapters/peewee_adapter.py)
- **Harness:** [`bench/run.py`](../../bench/run.py) · [`bench/worker.py`](../../bench/worker.py) · [`bench/metrics.py`](../../bench/metrics.py) · [`bench/proxy.py`](../../bench/proxy.py) · [`bench/results.json`](../../bench/results.json)

```bash
# Install the optional benchmark dependency group and compile pgdorm in --release mode
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release

# Quick smoke run (~15s across all 7 ORMs on a testcontainers PostgreSQL 18)
uv run --no-sync python -m bench.run --scale quick

# Full published run and regenerate charts + tables
uv run --no-sync python -m bench.run --scale full --output bench/results.json
uv run --no-sync python tools/docsgen sync
```

Spot an optimization for any peer ORM adapter that stays idiomatic (no raw SQL strings)? Open a merge request against `bench/adapters/` — if a peer gets faster, we'll re-run and publish the updated numbers!

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Epilogue](../story/epilogue.md) | [Cast →](../story/cast.md) |
<!-- /dorm:nav -->
