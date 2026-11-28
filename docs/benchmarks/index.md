# Benchmarks — What Specialization Buys

> [!NOTE]
> **An openly opinionated benchmark.** These seven workloads were chosen specifically to measure what focusing 100% on **PostgreSQL 18 + Python 3.15 + Rust** unlocks — wire pipelining, `UNNEST` / `= ANY($1)` plan stability, slotted binary hydration, zero-hydration wire JSON, 2-RTT graph loading, zero-copy Arrow/Polars streams, and 1-RTT temp staging with `MERGE … RETURNING`.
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
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split-load · 50,000 Polars · 1,000u+1,000i merge · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-11-28T14:02:29+00:00` · rev `roklorusqzlo/2aff6b6f0831`
<!-- /dorm:bench -->

---

## Executive summary

<!-- dorm:bench summary -->
| Scenario | Metric | `pgdorm` | Best Peer ORM | Median Peer | Ratio vs Best Peer |
| :--- | :--- | ---: | ---: | ---: | ---: |
| 1. Multi-Stmt Transaction | Wire RTTs | **1 RTT** | 4 RTTs (SQLAlchemy 2) | 4 RTTs | 4.0× |
| 2. Bulk Insert (10k) | Client CPU instr | **623.6M** | 775.5M (SQLModel) | 2.11B | 1.2× |
| 3. OLTP Read (10k) | Retained heap | **383 B/row** | 530 B/row (Piccolo ORM) | 923 B/row | 1.4× |
| 4. API JSON (2k) | Client CPU instr | **13.7M** | 81.6M (Django ORM) | 111.1M | 6.0× |
| 5. Split Load (200+2k) | Client CPU instr | **50.0M** | 121.6M (SQLAlchemy 2) | 142.4M | 2.4× |
| 6a. PG → Polars (50k) | Client CPU instr | **245.1M** | 1.53B (Django ORM) | 2.34B | 6.2× |
| 6b. Polars → PG (50k) | Client CPU instr | **253.8M** | 4.90B (SQLModel) | 11.36B | 19.3× |
| 7. Nightly Merge (2k) | Wire RTTs | **1 RTT** | 5 RTTs (SQLAlchemy 2) | 6 RTTs | 5.0× |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Honest findings & where `pgdorm` did *not* win:**
>
> - **Tiny 4-row transactions on 0 ms localhost (`pipeline_tx`):** Tortoise (`1.70M` instr) and Peewee (`1.92M`) retired slightly *fewer* client CPU instructions than `pgdorm` (`2.37M`) on a 4-row checkout! Why? `pgdorm` compiled four fresh typed ASTs per call (without `pg.prepare()`) and crossed the PyO3/Tokio async boundary. The architectural win here is **wire RTTs (`1` vs `4–5`)**, which dominates as soon as your database sits across a network (>0.5 ms ping) — and highlights `pg.prepare()` as the right tool for hot micro-queries.
> - **Bulk insert SQL shapes (`bulk_insert`):** SQLAlchemy 2, SQLModel, and Tortoise also achieved `1` insert SQL shape across varied batch sizes thanks to `asyncpg`'s pipelined `executemany` (only Django, Peewee, and Piccolo emitted `5` distinct multi-row `VALUES` strings). However, **only `pgdorm`** stayed at `1` shape for `IN` / `= ANY($1)` lookups (`1` vs `5` for every peer), and still retired fewer CPU instructions (`624M` vs `776M+`) in `1` RTT.
> - **Native Arrow memory (`arrow_polars`):** `pgdorm`'s `9 KiB` peak Python heap reflects zero Python row allocation; Polars' Arrow column buffers still live in native Rust memory (counted outside `tracemalloc`, though still compact and GC-free).

---

## 1. Multi-Statement Transaction (`pipeline_tx`)

Insert **1 booking + 3 charges + commit** atomically. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pg.currval()`, and `COMMIT` into **1 single round trip** via `tx.pipeline(commit=True)` ([Chapter 10](../story/10_pipelining_prepared_stream.md)).

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM | Wire RTTs | Client CPU Instr | CPU Cycles | Wire Sent / Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 2.4M | 2.0M | 502 B / 495 B | 3.30 ms (±1.47) |
| Peewee | **4** | 1.9M | 2.0M | 745 B / 234 B | 2.79 ms (±1.07) |
| Django ORM | **4** | 2.4M | 2.6M | 568 B / 214 B | 5.34 ms (±4.92) |
| SQLAlchemy 2 | **4** | 3.8M | 4.3M | 395 B / 201 B | 6.47 ms (±1.09) |
| SQLModel | **4** | 4.4M | 4.7M | 395 B / 201 B | 6.59 ms (±1.59) |
| Tortoise ORM | **5** | 1.7M | 2.0M | 551 B / 322 B | 2.83 ms (±1.95) |
| Piccolo ORM | **5** | 2.5M | 2.1M | 465 B / 291 B | 2.88 ms (±1.05) |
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
| **pgdorm** | 623.6M | 1 | 528.5 KiB | 1 | 1 | 58.65 ms |
| SQLModel | 775.5M | 3 | 1.03 MiB | 1 | 5 | 91.97 ms |
| SQLAlchemy 2 | 781.7M | 3 | 1.03 MiB | 1 | 5 | 90.83 ms |
| Tortoise ORM | 1.37B | 13 | 1.02 MiB | 1 | 5 | 170.8 ms |
| Django ORM | 2.11B | 12 | 509.8 KiB | 5 | 5 | 176.9 ms |
| Peewee | 2.28B | 12 | 547.5 KiB | 5 | 5 | 217.7 ms |
| Piccolo ORM | 3.68B | 13 | 1007.9 KiB | 5 | 5 | 312.4 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why `1` SQL shape protects PostgreSQL's plan cache**
>
> Multi-row `VALUES ($1..$5), ($6..$10), ...` and variable-length `WHERE code IN ($1, ..., $N)` force PostgreSQL to parse, plan, and cache a fresh prepared statement for every distinct batch or list length — bloating connection memory and fracturing `pg_stat_statements`. With `UNNEST` and `= ANY($1)`, 3 items and 3,000 items hit **one** prepared statement and **one** round trip.

---

## 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

Hydrate **10,000 typed ORM model instances** in order. No pipelining, no Arrow, no wire shortcuts — pure binary decode from PostgreSQL into Python 3.15 `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | CPU Instr | Retained (B/row) | Peak Py Heap | RTTs | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 139.7M | 383 B | 3.66 MiB | 1 | 713.9 KiB | 12.88 ms |
| Django ORM | 433.2M | 532 B | 5.89 MiB | 1 | 770.8 KiB | 35.66 ms |
| SQLAlchemy 2 | 522.2M | 1839 B | 19.59 MiB | 3 | 714.0 KiB | 43.15 ms |
| Peewee | 544.8M | 923 B | 8.89 MiB | 1 | 741.5 KiB | 44.23 ms |
| SQLModel | 616.2M | 2082 B | 21.90 MiB | 3 | 714.0 KiB | 53.11 ms |
| Tortoise ORM | 753.4M | 550 B | 6.39 MiB | 2 | 714.1 KiB | 53.63 ms |
| Piccolo ORM | 790.5M | 530 B | 8.41 MiB | 2 | 714.1 KiB | 53.59 ms |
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
| **pgdorm (`pool.json()`)** | 13.7M | 261.5 KiB | 1 | 142.8 KiB | 3.21 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 67.3M | 980.8 KiB | 1 | 142.8 KiB | 9.11 ms |
| Django ORM | 81.6M | 1.78 MiB | 1 | 153.4 KiB | 11.62 ms |
| Peewee | 90.4M | 1.56 MiB | 1 | 147.6 KiB | 10.91 ms |
| Piccolo ORM | 94.2M | 1.71 MiB | 2 | 142.9 KiB | 10.75 ms |
| Tortoise ORM | 111.1M | 1.68 MiB | 2 | 142.9 KiB | 12.19 ms |
| SQLAlchemy 2 | 120.3M | 3.97 MiB | 3 | 142.8 KiB | 13.97 ms |
| SQLModel | 146.7M | 4.42 MiB | 3 | 142.8 KiB | 18.19 ms |
<!-- /dorm:bench -->

---

## 5. Parent + Children Graph Load (`split_load`)

Load **200 bookings + 2,000 charges** (10 charges per booking) without N+1 queries or Cartesian row duplication. `pgdorm` uses `pool.split_load()` (`= ANY($1)`, **2 RTTs**, [Chapter 5](../story/05_joins_and_folios.md)) against `selectinload()` (SQLAlchemy/SQLModel), `prefetch_related()` (Django/Tortoise), `prefetch()` (Peewee), and Piccolo's idiomatic 2-query `is_in()` load.

![Parent and children graph load CPU instructions and RTTs chart](../assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | CPU Instr | Wire RTTs | Peak Py Heap | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 50.0M | 2 | 1005.0 KiB | 183.7 KiB | 5.53 ms |
| SQLAlchemy 2 | 121.6M | 4 | 4.42 MiB | 183.7 KiB | 14.77 ms |
| Peewee | 126.3M | 2 | 1.93 MiB | 142.7 KiB | 12.83 ms |
| Tortoise ORM | 126.8M | 4 | 1.15 MiB | 183.9 KiB | 12.07 ms |
| SQLModel | 142.4M | 4 | 4.92 MiB | 183.7 KiB | 20.50 ms |
| Django ORM | 165.9M | 2 | 2.21 MiB | 142.7 KiB | 17.28 ms |
| Piccolo ORM | 172.1M | 4 | 1.35 MiB | 183.9 KiB | 16.29 ms |
<!-- /dorm:bench -->

---

## 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

Export **50,000 rows** from PostgreSQL into a `polars.DataFrame`, and ingest **50,000 rows** from Polars back into PostgreSQL. `pgdorm` streams PostgreSQL `COPY BINARY` directly into and out of Apache Arrow RecordBatches (`__arrow_c_stream__`) without creating Python row objects ([Chapter 16](../story/16_arrow_polars_analytics.md)).

![PostgreSQL to Polars export and ingest CPU instructions chart](../assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Export Instr | Export Peak Py | Export ms | Ingest Instr | Wire Sent | Ingest ms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 245.1M | 9.3 KiB | 39.19 ms | 253.8M | 2.68 MiB | 74.69 ms |
| Django ORM | 1.53B | 31.44 MiB | 127.7 ms | 11.36B | 2.53 MiB | 909.4 ms |
| Piccolo ORM | 1.84B | 32.03 MiB | 135.3 ms | 19.45B | 4.92 MiB | 1699.0 ms |
| Peewee | 2.03B | 26.63 MiB | 162.1 ms | 12.44B | 2.76 MiB | 1240.3 ms |
| SQLAlchemy 2 | 2.34B | 31.20 MiB | 179.3 ms | 4.94B | 5.16 MiB | 534.7 ms |
| Tortoise ORM | 2.42B | 32.71 MiB | 169.6 ms | 7.79B | 5.16 MiB | 900.1 ms |
| SQLModel | 5.66B | 110.63 MiB | 500.2 ms | 4.90B | 5.16 MiB | 533.4 ms |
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
| **pgdorm** | **1** | 116.2M | 1.04 MiB | 127.9 KiB / 107.8 KiB | 24.88 ms |
| SQLAlchemy 2 | **5** | 304.5M | 3.94 MiB | 259.7 KiB / 112.3 KiB | 53.79 ms |
| SQLModel | **5** | 316.8M | 4.15 MiB | 259.7 KiB / 112.3 KiB | 53.78 ms |
| Peewee | **6** | 649.8M | 3.33 MiB | 207.9 KiB / 82.0 KiB | 71.27 ms |
| Piccolo ORM | **6** | 759.6M | 2.64 MiB | 240.6 KiB / 141.8 KiB | 92.13 ms |
| Tortoise ORM | **7** | 799.4M | 3.89 MiB | 476.8 KiB / 147.6 KiB | 96.72 ms |
| Django ORM | **6** | 2.60B | 7.99 MiB | 297.3 KiB / 82.0 KiB | 234.3 ms |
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
