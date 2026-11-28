# Benchmarks — What Specialization Buys

> [!NOTE]
> **An openly opinionated benchmark.** These ten workloads were chosen specifically to measure what focusing 100% on **PostgreSQL 18 + Python 3.15 + Rust** unlocks — wire pipelining (`tx.pipeline(commit=True)` + `pg.prepare()`), constant-shape `UNNEST` / `= ANY($1)` prepared statements, slotted binary hydration, Rust-encoded wire JSON, 2-RTT graph loading, Rust `COPY BINARY` + zero-copy Arrow handoff, 1-RTT temp staging with `MERGE … RETURNING OLD/NEW`, 1-RTT multi-tenant Row-Level Security (`local_settings=`), 1-RTT nested JSONB APIs (`pg.lateral_jsonb()` + `pool.json()`), and zero-copy DuckDB Reverse ETL.
>
> **This is not a critique of SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee.** General-purpose ORMs make thoughtful, battle-tested trade-offs to support multiple databases, legacy Python versions, and decades of ecosystem plugins. Here we ask a narrower question: *if you commit to PostgreSQL 18 alone, how much work disappears?* And wherever `pgdorm` does *not* win, we report that openly too.

## How we measure (deterministic first, wall-clock second)

Wall-clock milliseconds fluctuate with background OS load, turbo boost, and Docker networking. Instead of leading with noisy timers, every benchmark runs each ORM in its **own isolated subprocess** (`bench/worker.py`) and leads with hardware and protocol-structural counters:

1. **Exact wire round trips (RTTs) & bytes** — counted objectively off the PostgreSQL v3 TCP stream by a local proxy (`bench/proxy.py`) as **network turnarounds** (each client→server write burst that begins after server bytes have arrived, post-startup). That accurately captures multi-wait protocols like `COPY FROM STDIN` (2 turnarounds) and pipelined flushes (1 turnaround) regardless of driver framing. We do **not** inject fake sleep delays: multiply `RTTs × your DB ping` for your network.
2. **Client CPU instructions retired** — read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (capturing **both** Python bytecode and native Rust/C extensions: `pgdorm-wire`, `asyncpg`, `psycopg_c`, SQLAlchemy Cython, Pydantic core). On Linux, where `libproc` is unavailable, `bench/metrics.py` falls back to `time.process_time_ns()` CPU time. Instruction counts show **<1% IQR jitter** on every workload except the tiny 4-row checkout (up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->2.6%<!-- /dorm:benchval -->).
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
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 50,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 20,000 DuckDB Reverse ETL · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-11-28T15:53:15+00:00` · rev `rnktxvqkprro/179a5ebc70b8`
<!-- /dorm:bench -->

---

## Executive summary

*Column legend across all tables below:* **RTTs** = wire turnarounds · **Instr** = client CPU instructions retired (median) · **Server ms** = PostgreSQL `pg_stat_statements` execution time · **Heap/row** = retained Python heap per model · **Peak Py** = peak Python `tracemalloc` heap · **ms (IQR)** = localhost wall time median and interquartile range (`Q3 − Q1`).

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| 1. Multi-Stmt Tx (`pg.prepare()`) | **1** vs 4 | **1.2M** | 1.7M (Tortoise ORM) | 1.4× |
| 2. Bulk Insert (10k) | **1** vs 3 | **645.5M** | 783.5M (SQLModel) | 1.2× |
| 3. OLTP Read (10k) | **1** vs 1 | **141.1M** | 434.4M (Django ORM) | 3.1× |
| 4. API JSON (2k) | **1** vs 1 | **13.8M** | 81.3M (Django ORM) | 5.9× |
| 5. Split Load (200+2k) | **2** vs 2 | **50.2M** | 121.6M (SQLAlchemy 2) | 2.4× |
| 6a. PG → Polars (50k) | **1** vs 1 | **249.3M** | 1.52B (Django ORM) | 6.1× |
| 6b. Polars → PG (50k) | **2** vs 3 | **253.7M** | 4.94B (SQLModel) | 19.5× |
| 7. Nightly Merge (2k) | **1** vs 5 | **118.9M** | 303.1M (SQLAlchemy 2) | 2.5× |
| 8. Multi-Tenant RLS | **1** vs 5 | **1.9M** | 3.2M (Peewee) | 1.7× |
| 9. Nested JSON API (200+2k) | **1** vs 2 | **2.7M** | 63.8M (Piccolo ORM) | 23.8× |
| 10. Reverse ETL DuckDB (20k) | **5** vs 4 | **250.5M** | 794.9M (Django ORM) | 3.2× |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Honest findings & where `pgdorm` did *not* win:**
>
> - **Tiny 4-row transactions on 0 ms localhost (`pipeline_tx`):** When compiling four fresh ad-hoc ASTs per call, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.4M<!-- /dorm:benchval -->`) retired slightly more client CPU instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Pre-compiling those hot inserts once with `pg.prepare()` cuts `pgdorm` down to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.2M<!-- /dorm:benchval -->`** — fewer instructions than every peer **and** in **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval -->` RTTs**. On 0 ms Docker loopback, wall-clock spread (`<!-- dorm:benchval pipeline_tx.pgdorm.wall_iqr -->1.18 ms<!-- /dorm:benchval -->` IQR) is dominated by loopback jitter; over any real network link, saving 3–4 RTTs dominates.
> - **Bulk insert & `IN` SQL shapes (`bulk_insert`):** SQLAlchemy 2, SQLModel, and Tortoise also achieved `1` insert SQL shape across varied batch sizes thanks to `asyncpg`'s pipelined `executemany` (only Django, Peewee, and Piccolo emitted `5` distinct multi-row `VALUES` strings). On `IN` lookups, peer adapters used default `.in_()` (`5` shapes; SQLAlchemy users can opt into `col == any_(array)` for `1` shape, and PG 18 squashes `IN` lists inside `pg_stat_statements` anyway). `pgdorm` still retired fewer client instructions (`<!-- dorm:benchval bulk_insert.pgdorm.instr -->645.5M<!-- /dorm:benchval -->` vs `<!-- dorm:benchval bulk_insert.best_peer.instr -->783.5M<!-- /dorm:benchval -->`+) in `<!-- dorm:benchval bulk_insert.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT.
> - **Native Arrow memory (`arrow_polars`):** `pgdorm`'s `<!-- dorm:benchval arrow_polars.export.pgdorm.peak_py -->8.3 KiB<!-- /dorm:benchval -->` export / `<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->7.0 KiB<!-- /dorm:benchval -->` ingest peak Python heap reflects zero Python row allocation; Arrow column buffers and the temporary `COPY` decode buffer live in native Rust memory (counted outside Python `tracemalloc`, though compact and GC-free). Also note `COPY FROM STDIN` requires `<!-- dorm:benchval arrow_polars.ingest.pgdorm.rtts -->2<!-- /dorm:benchval -->` true network turnarounds (`Query` → `CopyInResponse` → `CopyData`/`CopyDone` → `ReadyForQuery`), while `Pool.copy_to_arrow()` runs in `<!-- dorm:benchval arrow_polars.export.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT.

---

## 1. Multi-Statement Transaction (`pipeline_tx`)

Insert **1 booking + 3 charges + commit** atomically. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pg.currval()`, and `COMMIT` into **1 single round trip** via `tx.pipeline(commit=True)` ([Chapter 10](../story/10_pipelining_prepared_stream.md)). We report **both** ad-hoc AST compilation per call and compile-once `pg.prepare()` templates.

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **1** | 1.2M | 0.45 ms | 502 B / 495 B | 2.50 ms (IQR 0.98) |
| **pgdorm (ad-hoc AST)** | **1** | 2.4M | 0.17 ms | 502 B / 495 B | 1.60 ms (IQR 1.18) |
| Peewee | **4** | 1.9M | 0.16 ms | 745 B / 234 B | 2.21 ms (IQR 0.36) |
| Django ORM | **4** | 2.4M | 0.09 ms | 568 B / 214 B | 2.71 ms (IQR 0.36) |
| SQLAlchemy 2 | **4** | 3.8M | 0.19 ms | 395 B / 201 B | 3.42 ms (IQR 1.32) |
| SQLModel | **4** | 4.4M | 0.17 ms | 395 B / 201 B | 3.19 ms (IQR 1.20) |
| Tortoise ORM | **5** | 1.7M | 0.19 ms | 551 B / 322 B | 2.67 ms (IQR 0.58) |
| Piccolo ORM | **5** | 2.6M | 0.17 ms | 467 B / 291 B | 2.55 ms (IQR 0.60) |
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
| **pgdorm** | 645.5M | 1 | 16.25 ms | 528.5 KiB | 1 / 1 | 59.77 ms |
| SQLModel | 783.5M | 3 | 22.71 ms | 1.03 MiB | 1 / 5 | 90.99 ms |
| SQLAlchemy 2 | 790.0M | 3 | 22.77 ms | 1.03 MiB | 1 / 5 | 90.85 ms |
| Tortoise ORM | 1.37B | 4 | 25.17 ms | 1.02 MiB | 1 / 5 | 140.0 ms |
| Django ORM | 2.11B | 3 | 18.27 ms | 507.2 KiB | 5 / 5 | 163.9 ms |
| Peewee | 2.33B | 3 | 19.44 ms | 1.12 MiB | 5 / 5 | 199.3 ms |
| Piccolo ORM | 3.71B | 5 | 19.54 ms | 1.02 MiB | 5 / 5 | 312.0 ms |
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
| **pgdorm** | 141.1M | 383 B | 3.66 MiB | 1 | 6.31 ms | 14.89 ms |
| Django ORM | 434.4M | 532 B | 5.89 MiB | 1 | 4.68 ms | 32.06 ms |
| SQLAlchemy 2 | 522.5M | 1834 B | 19.54 MiB | 3 | 5.32 ms | 43.01 ms |
| Peewee | 539.4M | 923 B | 8.89 MiB | 1 | 7.33 ms | 42.47 ms |
| SQLModel | 615.7M | 2075 B | 21.84 MiB | 3 | 4.21 ms | 49.93 ms |
| Tortoise ORM | 739.7M | 543 B | 6.32 MiB | 2 | 4.51 ms | 51.71 ms |
| Piccolo ORM | 790.3M | 535 B | 8.46 MiB | 2 | 4.31 ms | 48.63 ms |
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
| **pgdorm (`pool.json()`)** | 13.8M | 261.5 KiB | 1 | 1.47 ms | 3.28 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 67.9M | 980.8 KiB | 1 | 2.19 ms | 7.29 ms |
| Django ORM | 81.3M | 1.78 MiB | 1 | 1.09 ms | 6.80 ms |
| Peewee | 89.8M | 1.56 MiB | 1 | 2.21 ms | 8.29 ms |
| Piccolo ORM | 93.8M | 1.73 MiB | 2 | 1.51 ms | 8.10 ms |
| Tortoise ORM | 110.1M | 1.74 MiB | 2 | 1.56 ms | 8.87 ms |
| SQLAlchemy 2 | 121.3M | 3.97 MiB | 3 | 2.37 ms | 12.85 ms |
| SQLModel | 147.1M | 4.42 MiB | 3 | 1.44 ms | 14.06 ms |
<!-- /dorm:bench -->

---

## 5. Parent + Children Graph Load (`split_load`)

Load **200 bookings + 2,000 charges** (10 charges per booking) without N+1 queries or Cartesian row duplication. `pgdorm` uses `pool.split_load()` (`= ANY($1)`, **2 RTTs**, [Chapter 5](../story/05_joins_and_folios.md)) against `selectinload()` (SQLAlchemy/SQLModel), `prefetch_related()` (Django/Tortoise), `prefetch()` (Peewee), and Piccolo's idiomatic 2-query `is_in()` load.

![Parent and children graph load CPU instructions and RTTs chart](../assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 50.2M | 2 | 1007.0 KiB | 0.91 ms | 5.84 ms |
| SQLAlchemy 2 | 121.6M | 4 | 4.42 MiB | 0.73 ms | 13.15 ms |
| Peewee | 126.6M | 2 | 1.93 MiB | 0.91 ms | 10.39 ms |
| Tortoise ORM | 126.6M | 4 | 1.11 MiB | 0.81 ms | 10.52 ms |
| SQLModel | 142.2M | 4 | 4.92 MiB | 0.81 ms | 14.06 ms |
| Django ORM | 170.9M | 2 | 2.21 MiB | 0.96 ms | 13.53 ms |
| Piccolo ORM | 172.6M | 4 | 1.34 MiB | 1.43 ms | 12.88 ms |
<!-- /dorm:bench -->

---

## 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

Export **50,000 rows** from PostgreSQL into a `polars.DataFrame`, and ingest **50,000 rows** from Polars back into PostgreSQL. `pgdorm` decodes and encodes PostgreSQL `COPY BINARY` inside Rust without creating Python row objects, then hands Apache Arrow `RecordBatch`es off zero-copy via `__arrow_c_stream__` ([Chapter 16](../story/16_arrow_polars_analytics.md)).

![PostgreSQL to Polars export and ingest CPU instructions chart](../assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr | Exp Peak Py | Exp RTTs | Ing Instr | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 249.3M | 8.3 KiB | 1 | 253.7M | 7.0 KiB | 2 |
| Django ORM | 1.52B | 31.44 MiB | 1 | 11.36B | 43.35 MiB | 3 |
| Piccolo ORM | 1.84B | 32.17 MiB | 2 | 19.66B | 34.56 MiB | 12 |
| Peewee | 2.01B | 26.63 MiB | 1 | 12.81B | 41.88 MiB | 7 |
| SQLAlchemy 2 | 2.36B | 31.15 MiB | 3 | 4.98B | 31.41 MiB | 7 |
| Tortoise ORM | 2.40B | 32.70 MiB | 2 | 7.78B | 30.08 MiB | 4 |
| SQLModel | 5.66B | 110.60 MiB | 3 | 4.94B | 31.41 MiB | 7 |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why Polars ingest is <!-- dorm:benchval arrow_polars.ingest.ratio_range -->19×–77×<!-- /dorm:benchval --> fewer CPU instructions**
>
> Peer ORMs must convert 50,000 columnar Polars rows into 50,000 Python `dict`s or model instances, encode each parameter, and ship chunked multi-row `INSERT`s across the wire. `pgdorm`'s `copy_from_arrow()` reads the Arrow C Stream buffers directly inside Rust and encodes binary `COPY FROM STDIN (FORMAT binary)` straight into PostgreSQL — peaking at **<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->7.0 KiB<!-- /dorm:benchval -->** of Python heap instead of <!-- dorm:benchval arrow_polars.ingest.peers.peak_py_range -->30.08 MiB–43.35 MiB<!-- /dorm:benchval -->.

---

## 7. Nightly Feed Merge (`staging_merge`)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, `MERGE … RETURNING merge_action(), sku, old.rate, new.rate` (PG 17 `MERGE … RETURNING` + PG 18 `OLD`/`NEW`), and `COMMIT` into **1 single round trip** ([Chapter 13](../story/13_staging_and_merge_import.md)). Peer ORMs run their idiomatic transactional select → diff → bulk update/upsert/insert workflow.

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 118.9M | 1.04 MiB | 13.24 ms | 127.9 KiB / 107.8 KiB | 25.06 ms |
| SQLAlchemy 2 | **5** | 303.1M | 3.94 MiB | 16.53 ms | 259.7 KiB / 112.3 KiB | 54.29 ms |
| SQLModel | **5** | 316.4M | 4.15 MiB | 16.75 ms | 259.7 KiB / 112.3 KiB | 55.30 ms |
| Peewee | **6** | 648.1M | 3.33 MiB | 14.62 ms | 207.9 KiB / 82.0 KiB | 69.94 ms |
| Piccolo ORM | **6** | 756.6M | 2.64 MiB | 26.55 ms | 240.6 KiB / 141.8 KiB | 89.11 ms |
| Tortoise ORM | **7** | 797.0M | 3.88 MiB | 16.14 ms | 476.8 KiB / 147.6 KiB | 95.57 ms |
| Django ORM | **6** | 2.60B | 7.99 MiB | 26.06 ms | 297.3 KiB / 82.0 KiB | 241.5 ms |
<!-- /dorm:bench -->

---

## 8. Multi-Tenant RLS Request (`rls_tenant_query`)

Switch to a `NOBYPASSRLS` PostgreSQL role and tenant context (`app.tenant_id`), read all rows visible under PostgreSQL `FORCE ROW LEVEL SECURITY` (**no** `WHERE tenant_id = …` clause — the database policy enforces isolation), update one item's balance with `RETURNING`, and commit. `pgdorm` fuses `BEGIN`, both `set_config(..., true)` calls, the `SELECT`, the `UPDATE … RETURNING`, and `COMMIT` into **<!-- dorm:benchval rls_tenant_query.pgdorm.rtts -->1<!-- /dorm:benchval --> single round trip** (`pool.transaction(local_settings=...)` + `tx.pipeline(commit=True)`, [Chapter 14](../story/14_multitenancy_rls.md)), staying 100% safe under PgBouncer transaction pooling. Peers require **<!-- dorm:benchval rls_tenant_query.peers.rtts_range -->5–7<!-- /dorm:benchval --> RTTs** per request.

![Multi-tenant RLS request wire RTTs chart](../assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 1.9M | 0.09 ms | 351 B / 1.7 KiB | 1.47 ms |
| Peewee | **5** | 3.2M | 0.11 ms | 621 B / 1.7 KiB | 3.21 ms |
| SQLAlchemy 2 | **5** | 5.9M | 0.12 ms | 287 B / 1.7 KiB | 4.24 ms |
| SQLModel | **5** | 6.1M | 0.11 ms | 287 B / 1.7 KiB | 3.84 ms |
| Piccolo ORM | **6** | 3.3M | 0.11 ms | 316 B / 1.8 KiB | 2.93 ms |
| Django ORM | **6** | 4.0M | 0.11 ms | 722 B / 1.8 KiB | 3.36 ms |
| Tortoise ORM | **7** | 4.5M | 0.15 ms | 398 B / 1.9 KiB | 3.54 ms |
<!-- /dorm:bench -->

---

## 9. Nested Parent + Children JSON API (`nested_json_api`)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` pushes nested JSONB construction into PostgreSQL via `pg.lateral_jsonb()` and streams UTF-8 JSON bytes straight out of Rust via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration — retiring **<!-- dorm:benchval nested_json_api.ratio_range -->24×–72×<!-- /dorm:benchval --> fewer client CPU instructions** than peers that load two result sets (`selectinload` / `prefetch_related` / 2-query) and serialize nested Python objects.

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 2.7M | 246.1 KiB | **1** | 6.59 ms | 7.24 ms |
| Piccolo ORM | 63.8M | 1.50 MiB | **4** | 0.92 ms | 6.56 ms |
| SQLAlchemy 2 | 135.9M | 4.45 MiB | **4** | 1.78 ms | 15.08 ms |
| Tortoise ORM | 153.2M | 2.02 MiB | **4** | 0.84 ms | 12.39 ms |
| SQLModel | 156.2M | 4.94 MiB | **4** | 1.82 ms | 16.98 ms |
| Peewee | 162.4M | 2.83 MiB | **2** | 1.01 ms | 12.74 ms |
| Django ORM | 193.8M | 3.10 MiB | **2** | 0.76 ms | 14.68 ms |
<!-- /dorm:bench -->

---

## 10. Reverse ETL via DuckDB (`reverse_etl_duckdb`)

Extract **20,000 events** from PostgreSQL into an in-process **DuckDB** analytical query (`GROUP BY` into 200 SKU/category summary buckets) and write the curated summaries **back into PostgreSQL** (updating 100 existing buckets and inserting 100 new buckets, returning the verified totals). `pgdorm` streams `COPY BINARY` straight into Arrow C Stream → DuckDB → `COPY BINARY` into `pg_temp` → `MERGE … RETURNING` ([Chapter 17](../story/17_arrow_duckdb_lakehouse.md)) without materializing 20,000 Python row dicts.

![Reverse ETL via DuckDB CPU instructions chart](../assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 250.5M | 82.5 KiB | 5 | 21.82 ms | 32.11 ms |
| Django ORM | 794.9M | 12.56 MiB | 5 | 17.52 ms | 78.52 ms |
| Piccolo ORM | 952.4M | 12.79 MiB | 6 | 10.79 ms | 74.72 ms |
| Peewee | 997.4M | 10.64 MiB | 4 | 10.91 ms | 83.68 ms |
| Tortoise ORM | 1.15B | 13.29 MiB | 7 | 14.87 ms | 95.37 ms |
| SQLAlchemy 2 | 1.24B | 12.63 MiB | 6 | 16.47 ms | 106.5 ms |
| SQLModel | 2.38B | 44.49 MiB | 6 | 15.84 ms | 188.9 ms |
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
