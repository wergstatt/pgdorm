# Benchmarks — What Specialization Buys

> [!NOTE]
> **An openly opinionated benchmark.** These seven workloads were chosen specifically to measure what focusing 100% on **PostgreSQL 18 + Python 3.15 + Rust** unlocks — wire pipelining, constant-shape `UNNEST` / `= ANY($1)` prepared statements, slotted binary hydration, Rust-encoded wire JSON, 2-RTT graph loading, Rust `COPY BINARY` + zero-copy Arrow handoff, and 1-RTT temp staging with `MERGE … RETURNING OLD/NEW`.
>
> **This is not a critique of SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee.** General-purpose ORMs make thoughtful, battle-tested trade-offs to support multiple databases, legacy Python versions, and decades of ecosystem plugins. Here we ask a narrower question: *if you commit to PostgreSQL 18 alone, how much work disappears?* And wherever `pgdorm` does *not* win, we report that openly too.

## How we measure (deterministic first, wall-clock second)

Wall-clock milliseconds fluctuate with background OS load, turbo boost, and Docker networking. Instead of leading with noisy timers, every benchmark runs each ORM in its **own isolated subprocess** (`bench/worker.py`) and leads with hardware and protocol-structural counters:

1. **Exact wire round trips (RTTs) & bytes** — counted objectively off the PostgreSQL v3 TCP stream by a local proxy (`bench/proxy.py`) as **network turnarounds** (each client→server write burst that begins after server bytes have arrived, post-startup). That accurately captures multi-wait protocols like `COPY FROM STDIN` (2 turnarounds) and pipelined flushes (1 turnaround) regardless of driver framing. We do **not** inject fake sleep delays: multiply `RTTs × your DB ping` for your network.
2. **Client CPU instructions retired** — read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (capturing **both** Python bytecode and native Rust/C extensions: `pgdorm-wire`, `asyncpg`, `psycopg_c`, SQLAlchemy Cython, Pydantic core). On Linux, where `libproc` is unavailable, `bench/metrics.py` falls back to `time.process_time_ns()` CPU time. Instruction counts show **<1% IQR jitter** on every workload except the tiny 4-row checkout (up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->1.7%<!-- /dorm:benchval -->).
3. **PostgreSQL server execution time (`Server ms`)** — measured via `pg_stat_statements.total_exec_time` delta per iteration (outside client CPU/time brackets) so work moved onto PostgreSQL (`UNNEST`, `MERGE`, `ANALYZE`) is visible alongside client CPU.
4. **Memory in a strictly separate pass** — `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a separate pass from CPU/time.
5. **SQL shape stability** — counted directly from `Parse` (`P`) and `Query` (`Q`) wire frames across 5 varying batch sizes and 5 varying `IN` / `= ANY($1)` list lengths.
6. **Localhost wall-clock time (`ms`)** — median of 11 runs after 3 warmups; spreads report **IQR (`Q3 − Q1`)**, not standard deviation.

### Fairness rules

- **Zero raw SQL strings in any ORM** — every peer uses its own fastest idiomatic ORM API (`insert().values()`, `bulk_create()`, `selectinload()`, `prefetch_related()`, `.values()`/`.dicts()`, `on_conflict()`), with driver/parameter-limit batch sizes (no artificial small `batch_size=1000` caps). Every adapter is compact and auditable in [`bench/adapters/`](../../bench/adapters/__init__.py).
- **Correctness asserted on every iteration** — row counts, foreign keys, JSON schemas, Polars shapes, and sorted `(action, sku, old_rate, new_rate)` merge deltas are verified outside the measured window.
- **Native sync paths respected** — Django ORM (`CONN_MAX_AGE=None`, `psycopg` v3) and Peewee (`psycopg` v3) run directly without artificial `sync_to_async` thread-hop overhead.

### Environment & versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split-load · 50,000 Polars · 1,000u+1,000i merge · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-11-28T14:48:58+00:00` · rev `zyppomksoons/7638e00e466a`
<!-- /dorm:bench -->

---

## Executive summary

*Column legend across all tables below:* **RTTs** = wire turnarounds · **Instr** = client CPU instructions retired (median) · **Server ms** = PostgreSQL `pg_stat_statements` execution time · **Heap/row** = retained Python heap per model · **Peak Py** = peak Python `tracemalloc` heap · **ms (IQR)** = localhost wall time median and interquartile range (`Q3 − Q1`).

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| 1. Multi-Stmt Transaction | **1** vs 4 | **2.4M** | 1.7M (Tortoise ORM) | 0.7× |
| 2. Bulk Insert (10k) | **1** vs 3 | **643.9M** | 781.1M (SQLAlchemy 2) | 1.2× |
| 3. OLTP Read (10k) | **1** vs 1 | **139.8M** | 435.4M (Django ORM) | 3.1× |
| 4. API JSON (2k) | **1** vs 1 | **14.0M** | 81.6M (Django ORM) | 5.8× |
| 5. Split Load (200+2k) | **2** vs 2 | **50.0M** | 121.5M (SQLAlchemy 2) | 2.4× |
| 6a. PG → Polars (50k) | **1** vs 1 | **247.4M** | 1.53B (Django ORM) | 6.2× |
| 6b. Polars → PG (50k) | **2** vs 3 | **253.8M** | 4.94B (SQLModel) | 19.5× |
| 7. Nightly Merge (2k) | **1** vs 5 | **119.3M** | 304.5M (SQLAlchemy 2) | 2.6× |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Honest findings & where `pgdorm` did *not* win:**
>
> - **Tiny 4-row transactions on 0 ms localhost (`pipeline_tx`):** Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`) retired slightly *fewer* client CPU instructions than `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.4M<!-- /dorm:benchval -->`, tied with Django at `<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`) on a 4-row checkout, and localhost wall-clock spread (`<!-- dorm:benchval pipeline_tx.pgdorm.wall_iqr -->0.56 ms<!-- /dorm:benchval -->` IQR on a `<!-- dorm:benchval pipeline_tx.pgdorm.wall_ms -->2.42 ms<!-- /dorm:benchval -->` median) reflects Docker loopback jitter on tiny sub-3 ms writes. Why the extra client instructions? `pgdorm` compiled four fresh typed ASTs per call (without `pg.prepare()`) and crossed the PyO3/Tokio async boundary. The architectural win here is **wire RTTs (`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval -->`)**, which dominates over any real network link — and highlights `pg.prepare()` for hot micro-queries.
> - **Bulk insert & `IN` SQL shapes (`bulk_insert`):** SQLAlchemy 2, SQLModel, and Tortoise also achieved `1` insert SQL shape across varied batch sizes thanks to `asyncpg`'s pipelined `executemany` (only Django, Peewee, and Piccolo emitted `5` distinct multi-row `VALUES` strings). On `IN` lookups, peer adapters used default `.in_()` (`5` shapes; SQLAlchemy users can opt into `col == any_(array)` for `1` shape, and PG 18 squashes `IN` lists inside `pg_stat_statements` anyway). `pgdorm` still retired fewer client instructions (`<!-- dorm:benchval bulk_insert.pgdorm.instr -->643.9M<!-- /dorm:benchval -->` vs `<!-- dorm:benchval bulk_insert.best_peer.instr -->781.1M<!-- /dorm:benchval -->`+) in `<!-- dorm:benchval bulk_insert.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT.
> - **Native Arrow memory (`arrow_polars`):** `pgdorm`'s `<!-- dorm:benchval arrow_polars.export.pgdorm.peak_py -->8.3 KiB<!-- /dorm:benchval -->` export / `<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->7.0 KiB<!-- /dorm:benchval -->` ingest peak Python heap reflects zero Python row allocation; Arrow column buffers and the temporary `COPY` decode buffer live in native Rust memory (counted outside Python `tracemalloc`, though compact and GC-free). Also note `COPY FROM STDIN` requires `<!-- dorm:benchval arrow_polars.ingest.pgdorm.rtts -->2<!-- /dorm:benchval -->` true network turnarounds (`Query` → `CopyInResponse` → `CopyData`/`CopyDone` → `ReadyForQuery`), while `Pool.copy_to_arrow()` runs in `<!-- dorm:benchval arrow_polars.export.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT.

---

## 1. Multi-Statement Transaction (`pipeline_tx`)

Insert **1 booking + 3 charges + commit** atomically. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pg.currval()`, and `COMMIT` into **1 single round trip** via `tx.pipeline(commit=True)` ([Chapter 10](../story/10_pipelining_prepared_stream.md)).

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM | RTTs | Instr | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 2.4M | 0.44 ms | 502 B / 495 B | 2.42 ms (IQR 0.56) |
| Peewee | **4** | 1.9M | 0.14 ms | 745 B / 234 B | 2.04 ms (IQR 0.78) |
| Django ORM | **4** | 2.4M | 0.08 ms | 568 B / 214 B | 2.61 ms (IQR 0.66) |
| SQLAlchemy 2 | **4** | 3.8M | 0.31 ms | 395 B / 201 B | 4.32 ms (IQR 1.62) |
| SQLModel | **4** | 4.4M | 0.18 ms | 395 B / 201 B | 3.69 ms (IQR 1.25) |
| Tortoise ORM | **5** | 1.7M | 0.17 ms | 551 B / 322 B | 2.63 ms (IQR 0.41) |
| Piccolo ORM | **5** | 2.5M | 0.15 ms | 465 B / 291 B | 2.71 ms (IQR 0.54) |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why RTTs matter more than microseconds once you leave localhost**
>
> Every ORM above ran against local Docker, where 4 extra round trips cost under a millisecond. Add `RTTs × your DB ping` for a networked deployment: at a **2 ms** ping, `1 RTT` adds **2 ms** while `4–5 RTTs` add **8–10 ms** — before PostgreSQL executes a single byte. At a **5 ms** ping, `1 RTT` vs `5 RTTs` is a **20 ms** latency floor difference on every checkout.

---

## 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

Insert **10,000 rows** with mixed types (`TEXT`, `INT4`, `NUMERIC(12,2)`, `BOOLEAN`, `TIMESTAMPTZ`), then audit distinct SQL shapes sent across **5 varying batch sizes** (`10, 37, 100, 250, 500`) and **5 varying `IN` / `= ANY($1)` list sizes** (`3, 17, 50, 120, 300`). `pgdorm` compiles `insert_many()` to `UNNEST(...) WITH ORDINALITY` and `in_any()` to `= ANY($1)` ([Chapter 3](../story/03_bulk_insert_and_upsert.md)).

![Bulk insert CPU instructions and SQL plan shapes chart](../assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | 643.9M | 1 | 15.91 ms | 528.5 KiB | 1 / 1 | 59.40 ms |
| SQLAlchemy 2 | 781.1M | 3 | 22.01 ms | 1.03 MiB | 1 / 5 | 89.49 ms |
| SQLModel | 783.3M | 3 | 21.78 ms | 1.03 MiB | 1 / 5 | 89.32 ms |
| Tortoise ORM | 1.37B | 4 | 24.99 ms | 1.02 MiB | 1 / 5 | 138.4 ms |
| Django ORM | 2.10B | 3 | 20.55 ms | 507.2 KiB | 5 / 5 | 162.9 ms |
| Peewee | 2.33B | 3 | 19.71 ms | 1.12 MiB | 5 / 5 | 199.9 ms |
| Piccolo ORM | 3.72B | 5 | 19.39 ms | 1.02 MiB | 5 / 5 | 312.6 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why `1` SQL shape protects prepared statements and plan caches**
>
> Multi-row `VALUES ($1..$5), ($6..$10), ...` and variable-length `WHERE code IN ($1, ..., $N)` emit a different SQL text for every distinct batch or list length — forcing drivers that auto-prepare (such as `asyncpg`, or `psycopg` 3 once a shape crosses its `prepare_threshold`) to parse and cache a separate prepared statement per length, splitting query logs, and (for multi-row `VALUES`) creating separate `pg_stat_statements` entries. (PostgreSQL 18 already squashes variable `IN` lists inside `pg_stat_statements`; with `UNNEST` and `= ANY($1)`, `pgdorm` gives you one SQL text, one prepared statement, and one cached plan across every list and batch size.)

---

## 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

Hydrate **10,000 typed ORM model instances** in order. No pipelining, no Arrow, no wire shortcuts — pure binary decode from PostgreSQL into Python 3.15 `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 139.8M | 383 B | 3.66 MiB | 1 | 4.12 ms | 12.56 ms |
| Django ORM | 435.4M | 532 B | 5.89 MiB | 1 | 5.42 ms | 32.73 ms |
| SQLAlchemy 2 | 522.1M | 1839 B | 19.58 MiB | 3 | 4.45 ms | 41.96 ms |
| Peewee | 540.5M | 923 B | 8.89 MiB | 1 | 4.91 ms | 40.51 ms |
| SQLModel | 617.4M | 2079 B | 21.87 MiB | 3 | 5.97 ms | 50.15 ms |
| Tortoise ORM | 746.2M | 548 B | 6.37 MiB | 2 | 4.34 ms | 50.62 ms |
| Piccolo ORM | 789.9M | 533 B | 8.43 MiB | 2 | 4.17 ms | 49.47 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why some peers need 2–3 RTTs for one `SELECT`**
>
> Watching the raw PG v3 wire caught two real-world protocol costs you never see in SQL logs:
>
> - **SQLAlchemy 2 & SQLModel (`3 RTTs`)**: `AsyncSession` implicitly issues `BEGIN` before the first `SELECT` and `ROLLBACK` on session close unless explicitly placed in `AUTOCOMMIT` mode.
> - **Tortoise & Piccolo (`2 RTTs`)**: `asyncpg`'s connection pool issues `SELECT pg_advisory_unlock_all(); CLOSE ALL; UNLISTEN *; RESET ALL;` as a second round trip on every `pool.release()`.
> - **`pgdorm` (`1 RTT`)** keeps pooled connections clean **by construction**: `pgdorm` exposes no raw SQL execution, forbids session-mutating functions in `pg.func()` (`set_config(..., false)`, session-level `pg_advisory_lock*`, `dblink_connect*`, `lo_*`), scopes `local_settings=` to `set_config(..., true)`, and discards any non-idle or aborted connection on drop — so idle checkouts need no `RESET ALL` round trip.

---

## 4. API JSON Endpoint (`api_json`)

Query **2,000 rows** and return a verified UTF-8 JSON byte payload ready for an HTTP response. We show **both** `pgdorm`'s zero-hydration `pool.json()` ([Chapter 18](../story/18_web_api_and_telemetry.md)) **and** `pgdorm` hydrating `__slots__` models + Pydantic `TypeAdapter.dump_json()` so you can see both apples-to-apples hydration and the zero-hydration leap.

![API JSON endpoint CPU instructions chart](../assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | 14.0M | 261.5 KiB | 1 | 1.84 ms | 3.16 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 67.8M | 980.8 KiB | 1 | 2.91 ms | 8.13 ms |
| Django ORM | 81.6M | 1.78 MiB | 1 | 2.46 ms | 8.19 ms |
| Peewee | 89.9M | 1.56 MiB | 1 | 1.57 ms | 7.87 ms |
| Piccolo ORM | 93.8M | 1.70 MiB | 2 | 0.82 ms | 7.25 ms |
| Tortoise ORM | 110.2M | 1.72 MiB | 2 | 1.57 ms | 8.91 ms |
| SQLAlchemy 2 | 120.7M | 3.96 MiB | 3 | 3.10 ms | 12.66 ms |
| SQLModel | 146.9M | 4.43 MiB | 3 | 2.76 ms | 16.07 ms |
<!-- /dorm:bench -->

---

## 5. Parent + Children Graph Load (`split_load`)

Load **200 bookings + 2,000 charges** (10 charges per booking) without N+1 queries or Cartesian row duplication. `pgdorm` uses `pool.split_load()` (`= ANY($1)`, **2 RTTs**, [Chapter 5](../story/05_joins_and_folios.md)) against `selectinload()` (SQLAlchemy/SQLModel), `prefetch_related()` (Django/Tortoise), `prefetch()` (Peewee), and Piccolo's idiomatic 2-query `is_in()` load.

![Parent and children graph load CPU instructions and RTTs chart](../assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 50.0M | 2 | 1005.1 KiB | 0.83 ms | 5.49 ms |
| SQLAlchemy 2 | 121.5M | 4 | 4.39 MiB | 2.32 ms | 13.87 ms |
| Tortoise ORM | 127.0M | 4 | 1.09 MiB | 0.76 ms | 10.81 ms |
| Peewee | 127.8M | 2 | 1.93 MiB | 1.36 ms | 10.65 ms |
| SQLModel | 142.3M | 4 | 4.87 MiB | 1.31 ms | 14.29 ms |
| Django ORM | 165.6M | 2 | 2.21 MiB | 2.11 ms | 15.10 ms |
| Piccolo ORM | 173.0M | 4 | 1.39 MiB | 1.32 ms | 13.26 ms |
<!-- /dorm:bench -->

---

## 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

Export **50,000 rows** from PostgreSQL into a `polars.DataFrame`, and ingest **50,000 rows** from Polars back into PostgreSQL. `pgdorm` decodes and encodes PostgreSQL `COPY BINARY` inside Rust without creating Python row objects, then hands Apache Arrow `RecordBatch`es off zero-copy via `__arrow_c_stream__` ([Chapter 16](../story/16_arrow_polars_analytics.md)).

![PostgreSQL to Polars export and ingest CPU instructions chart](../assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr | Exp Peak Py | Exp RTTs | Ing Instr | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 247.4M | 8.3 KiB | 1 | 253.8M | 7.0 KiB | 2 |
| Django ORM | 1.53B | 31.44 MiB | 1 | 11.35B | 43.35 MiB | 3 |
| Piccolo ORM | 1.84B | 32.21 MiB | 2 | 19.70B | 34.56 MiB | 12 |
| Peewee | 2.02B | 26.63 MiB | 1 | 12.81B | 41.88 MiB | 7 |
| SQLAlchemy 2 | 2.35B | 31.18 MiB | 3 | 4.94B | 31.41 MiB | 7 |
| Tortoise ORM | 2.40B | 32.73 MiB | 2 | 7.74B | 30.05 MiB | 4 |
| SQLModel | 5.69B | 110.61 MiB | 3 | 4.94B | 31.42 MiB | 7 |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why Polars ingest is <!-- dorm:benchval arrow_polars.ingest.ratio_range -->19×–78×<!-- /dorm:benchval --> fewer CPU instructions**
>
> Peer ORMs must convert 50,000 columnar Polars rows into 50,000 Python `dict`s or model instances, encode each parameter, and ship chunked multi-row `INSERT`s across the wire. `pgdorm`'s `copy_from_arrow()` reads the Arrow C Stream buffers directly inside Rust and encodes binary `COPY FROM STDIN (FORMAT binary)` straight into PostgreSQL — peaking at **<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->7.0 KiB<!-- /dorm:benchval -->** of Python heap instead of <!-- dorm:benchval arrow_polars.ingest.peers.peak_py_range -->30.05 MiB–43.35 MiB<!-- /dorm:benchval -->.

---

## 7. Nightly Feed Merge (`staging_merge`)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, `MERGE … RETURNING merge_action(), sku, old.rate, new.rate` (PG 17 `MERGE … RETURNING` + PG 18 `OLD`/`NEW`), and `COMMIT` into **1 single round trip** ([Chapter 13](../story/13_staging_and_merge_import.md)). Peer ORMs run their idiomatic transactional select → diff → bulk update/upsert/insert workflow.

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 119.3M | 1.04 MiB | 13.12 ms | 127.9 KiB / 107.8 KiB | 24.71 ms |
| SQLAlchemy 2 | **5** | 304.5M | 3.94 MiB | 16.90 ms | 259.7 KiB / 112.3 KiB | 54.20 ms |
| SQLModel | **5** | 318.3M | 4.15 MiB | 16.49 ms | 259.7 KiB / 112.3 KiB | 55.17 ms |
| Peewee | **6** | 649.2M | 3.33 MiB | 14.95 ms | 207.9 KiB / 82.0 KiB | 71.24 ms |
| Piccolo ORM | **6** | 760.2M | 2.64 MiB | 27.02 ms | 240.6 KiB / 141.8 KiB | 90.40 ms |
| Tortoise ORM | **7** | 800.5M | 3.87 MiB | 16.24 ms | 476.8 KiB / 147.6 KiB | 96.73 ms |
| Django ORM | **6** | 2.61B | 7.99 MiB | 25.16 ms | 297.3 KiB / 82.0 KiB | 241.2 ms |
<!-- /dorm:bench -->

---

## Beyond speed: PostgreSQL 18 capabilities

Performance is only half of what single-database specialization unlocks. Many of `pgdorm`'s core features are **first-class typed primitives** that general multi-database ORMs either cannot model or must drop down to raw SQL for:

| Capability | `pgdorm` (100% PG 18+) | General multi-DB Python ORMs |
| :--- | :--- | :--- |
| **1-RTT multi-statement pipelines** (`BEGIN` + DML + `currval` + `COMMIT`) | Native (`tx.pipeline(commit=True)`) | Not exposed by the ORM (driver-level pipeline mode in `psycopg` 3) |
| **PG 18 `MERGE … RETURNING OLD/NEW` + `pg_temp` staging** | Native 1-RTT (`pipe.stage()` + `pg.merge()`) | Select + Python diff + bulk write, or raw SQL |
| **PG 18 `PRIMARY KEY (… WITHOUT OVERLAPS)`** | Native (`pg.TemporalPrimaryKey`) | `EXCLUDE USING gist` constraint (first-class in Django/SQLAlchemy PG extras); no temporal PK/FK |
| **PG 18 `VIRTUAL` generated columns & `uuidv7()`** | Native (`pg.generated(..., virtual=True)`, `pg.uuidv7()`) | Supported via dialect options (`Computed(persisted=False)`) or server defaults / `uuid.uuid7()`; no PG 18 awareness |
| **Zero-hydration wire JSON (`pool.json()`)** | Native (encoded directly from PG binary rows in Rust) | Hydrate rows/dicts + Python serializer |
| **Arrow C Stream handoff (`COPY BINARY` ↔ Polars/DuckDB)** | Native (`pool.arrow()`, `copy_from_arrow()`, `copy_to_arrow()`) | External drivers (`adbc-driver-postgresql` / `connectorx`) or ORM row/dict loops |
| **Constant SQL shapes (`UNNEST` + `= ANY($1)`)** | Enforced by compiler (1 prepared statement per query) | Varies; `IN (...)` defaults to N shapes (opt-in `any_()` in SQLAlchemy; PG 18 squashes `IN` in `pg_stat_statements`) |
| **Query-build-time guardrails** (`JoinLintError`, `UnsafeDmlError`, zero raw SQL) | Enforced before the wire | Opt-in linters (e.g. SQLAlchemy cartesian-product warning) or runtime surprises |
| **PgBouncer transaction-pooling hygiene** (`local_settings=`, `on_commit="drop"`) | Native, lint-enforced | Manual `SET LOCAL` & session care |

---

## Audit & reproduce it yourself

Every adapter, harness script, and raw measurement lives in [`bench/`](../../bench/README.md). Note that hardware CPU instruction/cycle counters (`proc_pid_rusage`) are macOS-only; on Linux the harness records OS CPU time (`time.process_time_ns()`) alongside wire RTTs, bytes, server execution time, and Python heap.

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
