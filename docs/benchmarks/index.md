# Benchmarks — What Specialization Buys

> [!NOTE]
> **An openly opinionated benchmark.** These workloads measure what committing 100% to **PostgreSQL + Python + Rust** buys: fewer network round trips, lower client CPU and memory overhead, stable query plans, and direct access to PostgreSQL's native capabilities as they evolve.
>
> **This is not a critique of SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee.** General-purpose ORMs make battle-tested trade-offs to support multiple databases and decades of ecosystem plugins. Here we ask a narrower question: *if you commit to PostgreSQL alone, how much work disappears?* Wherever `pgdorm` does *not* win, we report that openly below.

## External benchmark · `tortoise/orm-benchmarks` (11 Ops × 3 Models)

Before our 10 PostgreSQL-specialized workloads below (which measure CPU instructions & wire RTTs, **lower is better**), here is how `pgdorm` performs on the third-party [`tortoise/orm-benchmarks`](https://github.com/tortoise/orm-benchmarks) suite — executing the **verbatim upstream peer ORM scripts** on PostgreSQL and measuring **throughput in rows/sec (higher is better)**.

<!-- dorm:bench-orm-tile -->
<article class="dorm-tile dorm-tile--featured" markdown="1">
<div class="dorm-tile__featured-body" markdown="1">
<div class="dorm-tile__kicker">Featured · Third-Party Suite (tortoise/orm-benchmarks)</div>

### [External ORM Benchmarks (11 Ops × 3 Models)](orm-benchmarks.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">Higher rows/s is better</span><span class="dorm-pill dorm-pill--ok">pgdorm: 45.0k / 121k (pipe)</span><span class="dorm-pill dorm-pill--muted">Best peer (Tortoise ORM): 28.9k</span><span class="dorm-pill dorm-pill--warn">Upstream peer code verbatim</span></div>

<p class="dorm-tile__blurb" markdown="span">Runs the **verbatim upstream peer suites** from `tortoise/orm-benchmarks` (Tortoise, Piccolo, SQLAlchemy 2, SQLModel, Peewee, Django) alongside `pgdorm` on PostgreSQL at 10 concurrent coroutines — measuring **throughput in rows/sec (higher is better)** across 33 CRUD workloads, from single inserts to wide 35-column JSONB scans.</p>

<div class="dorm-tile__cta" aria-hidden="true">Explore all 4 breakdown charts &amp; honest trade-offs →</div>
</div>
<div class="dorm-tile__featured-chart" markdown="1">
![tortoise/orm-benchmarks overall geometric mean rows/sec chart](../assets/art/diagrams/bench-orm-benchmarks.svg)
</div>
</article>
<!-- /dorm:bench-orm-tile -->

## Explore the 10 PostgreSQL-specialized workloads

Click any tile to dive into the workload's full metric table, PostgreSQL wire mechanics, and side-by-side contender code tabs extracted straight from [`bench/adapters/`](../../bench/adapters/__init__.py).

<!-- dorm:bench-mosaic -->
<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 01</div>

### [Multi-Statement Transaction](pipeline-tx.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">1 RTT vs 4–5</span><span class="dorm-pill dorm-pill--primary">1.5× fewer CPU instr</span></div>

<div class="dorm-tile__chart" markdown="1">
![Multi-Statement Transaction benchmark chart](../assets/art/diagrams/bench-pipeline-tx.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Insert 1 booking + 3 charges + commit: 1-RTT pipeline vs 4–5 RTT peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 02</div>

### [Bulk Insert & Plan Hygiene](bulk-insert.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">1 / 1 SQL shapes</span><span class="dorm-pill dorm-pill--ok">1 RTT</span><span class="dorm-pill dorm-pill--primary">2.9× CPU</span></div>

<div class="dorm-tile__chart" markdown="1">
![Bulk Insert & Plan Hygiene benchmark chart](../assets/art/diagrams/bench-bulk-insert.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Insert 10,000 rows and audit SQL shapes across 5 batch sizes and 5 IN/ANY lengths.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 03</div>

### [Bulk OLTP Read & Slotted Memory](bulk-read-oltp.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">2.3× fewer CPU instr</span><span class="dorm-pill dorm-pill--primary">383 B/row __slots__</span></div>

<div class="dorm-tile__chart" markdown="1">
![Bulk OLTP Read & Slotted Memory benchmark chart](../assets/art/diagrams/bench-oltp-read.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Hydrate 10,000 typed ORM instances in order: binary decode CPU and heap/model.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 04</div>

### [API JSON Endpoint](api-json.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">4.2× fewer CPU instr</span><span class="dorm-pill dorm-pill--primary">262.2 KiB peak Py</span></div>

<div class="dorm-tile__chart" markdown="1">
![API JSON Endpoint benchmark chart](../assets/art/diagrams/bench-api-json.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Query 2,000 rows and emit verified UTF-8 JSON bytes ready for HTTP — comparing Rust wire-encoded `pool.json()` and OLTP+Pydantic.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 05</div>

### [Parent + Children Graph Load](split-load.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">1.6× fewer CPU instr</span><span class="dorm-pill dorm-pill--primary">2 RTTs</span></div>

<div class="dorm-tile__chart" markdown="1">
![Parent + Children Graph Load benchmark chart](../assets/art/diagrams/bench-split-load.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Load 200 bookings + 2,000 charges with zero N+1 queries and zero Cartesian blowup: `split_load()` vs `selectinload()` / `prefetch_related()`.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 06</div>

### [PostgreSQL ↔ Polars Bridge](arrow-polars.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">Export 3.5×</span><span class="dorm-pill dorm-pill--ok">Ingest 7.9×</span><span class="dorm-pill dorm-pill--primary">7.0 KiB Py peak</span></div>

<div class="dorm-tile__chart" markdown="1">
![PostgreSQL ↔ Polars Bridge benchmark chart](../assets/art/diagrams/bench-arrow-polars.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Export 50,000 rows into Polars and ingest 50,000 rows back into PostgreSQL — Rust `COPY BINARY` + Arrow C Stream vs row/dict loops.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 07</div>

### [Nightly Feed Merge](staging-merge.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">1 RTT vs 4–7</span><span class="dorm-pill dorm-pill--primary">2.5× CPU</span></div>

<div class="dorm-tile__chart" markdown="1">
![Nightly Feed Merge benchmark chart](../assets/art/diagrams/bench-staging-merge.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Sync 1,000 updates + 1,000 new SKUs and return `(action, sku, old_rate, new_rate)` deltas in 1 fused temp-stage + `MERGE … RETURNING OLD/NEW` round trip.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 08</div>

### [Multi-Tenant RLS Request](rls-tenant-query.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">1 RTT vs 5–7</span><span class="dorm-pill dorm-pill--primary">2.1× CPU</span></div>

<div class="dorm-tile__chart" markdown="1">
![Multi-Tenant RLS Request benchmark chart](../assets/art/diagrams/bench-rls-tenant.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Switch role + `app.tenant_id` via transaction-local settings, run an RLS-enforced SELECT + UPDATE RETURNING, and commit in 1 PgBouncer-safe RTT.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 09</div>

### [Nested Parent + Children JSON API](nested-json-api.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">1.0× fewer CPU instr</span><span class="dorm-pill dorm-pill--primary">1 RTT</span></div>

<div class="dorm-tile__chart" markdown="1">
![Nested Parent + Children JSON API benchmark chart](../assets/art/diagrams/bench-nested-json.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Return 200 bookings with 2,000 nested charges as UTF-8 JSON bytes — `pg.lateral_jsonb()` + `pool.json()` in 1 RTT vs prefetch + Python encode.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 10</div>

### [Reverse ETL via DuckDB](reverse-etl-duckdb.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">2.4× fewer CPU instr</span><span class="dorm-pill dorm-pill--primary">81.4 KiB peak Py</span></div>

<div class="dorm-tile__chart" markdown="1">
![Reverse ETL via DuckDB benchmark chart](../assets/art/diagrams/bench-reverse-etl.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Extract 20,000 events into in-process DuckDB, aggregate 200 summary buckets, and merge curated results back into PostgreSQL via Arrow + `COPY BINARY`.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 11</div>

### [Deep Multi-Join Stay Graph](deep-join-graph.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">2.8× fewer CPU instr</span><span class="dorm-pill dorm-pill--primary">2 RTTs</span></div>

<div class="dorm-tile__chart" markdown="1">
![Deep Multi-Join Stay Graph benchmark chart](../assets/art/diagrams/bench-deep-join-graph.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Hydrate 200 active stays across 7 tables (4-hop N:1 chain + 2 parallel 1:N branches): nested `.into()` + `= ANY($1)` pipeline (2 RTT) vs ORM eager loaders.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

</div>
<!-- /dorm:bench-mosaic -->

## Where `pgdorm` did *not* win (honest trade-offs)

> [!IMPORTANT]
> **Trade-offs & edge cases across the 10 workloads:**
>
> - **Tiny 4-row transactions on 0 ms localhost ([Multi-Stmt Tx](pipeline-tx.md)):** Compiling four fresh ad-hoc ASTs per call retired slightly more client CPU instructions (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.6M<!-- /dorm:benchval -->`) than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Pre-compiling those hot inserts once with `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->981k<!-- /dorm:benchval -->`** — fewer instructions than every peer **and** **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval -->` RTTs**.
> - **Bulk insert & `IN` SQL shapes ([Bulk Insert](bulk-insert.md)):** SQLAlchemy 2, SQLModel, and Tortoise also achieved `1` insert SQL shape across varied batch sizes via `asyncpg`'s pipelined `executemany`. On `IN` lookups, peers used default `.in_()` (`5` shapes; SQLAlchemy users can opt into `any_()` for `1` shape, and PostgreSQL squashes `IN` lists inside `pg_stat_statements`). `pgdorm` still retired fewer client instructions (`<!-- dorm:benchval bulk_insert.pgdorm.instr -->217.1M<!-- /dorm:benchval -->` vs `<!-- dorm:benchval bulk_insert.best_peer.instr -->1.35B<!-- /dorm:benchval -->`+) in `<!-- dorm:benchval bulk_insert.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT.
> - **Native Arrow memory ([PG ↔ Polars](arrow-polars.md)):** `pgdorm`'s `<!-- dorm:benchval arrow_polars.export.pgdorm.peak_py -->8.7 KiB<!-- /dorm:benchval -->` export / `<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->7.0 KiB<!-- /dorm:benchval -->` ingest peak Python heap reflects zero Python row allocation; Arrow column buffers and the temporary `COPY` decode buffer live in native Rust memory (counted outside Python `tracemalloc`, though compact and GC-free). `COPY FROM STDIN` requires `<!-- dorm:benchval arrow_polars.ingest.pgdorm.rtts -->2<!-- /dorm:benchval -->` true network turnarounds, while `Pool.copy_to_arrow()` runs in `<!-- dorm:benchval arrow_polars.export.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT.
> - **Server-side JSONB & DuckDB Reverse ETL trade-offs ([Nested JSON API](nested-json-api.md), [Reverse ETL DuckDB](reverse-etl-duckdb.md)):** Pushing nested JSONB assembly into PostgreSQL (`pg.lateral_jsonb()`) shifts ~6.6 ms of work onto PostgreSQL while cutting Python CPU 24×–72× and dropping to 1 RTT. On DuckDB Reverse ETL, `pgdorm` takes **5 RTTs** vs Peewee's **4 RTTs** (and higher `Server ms` for `pg_temp` staging + `MERGE`) because `COPY FROM STDIN` takes 2 network turnarounds — trading 1 extra RTT for **3.2×–9.5× fewer client CPU instructions** and **`<!-- dorm:benchval reverse_etl_duckdb.pgdorm.peak_py -->81.4 KiB<!-- /dorm:benchval -->` peak Python heap** vs 10.6–44.5 MiB for peer ORMs.

---

## How we measure (deterministic first, wall-clock second)

Wall-clock milliseconds fluctuate with OS load, turbo boost, and Docker networking. Every benchmark runs each ORM in its **own isolated subprocess** (`bench/worker.py`) and leads with hardware and protocol-structural counters:

1. **Exact wire round trips (RTTs) & bytes** — counted objectively off the PostgreSQL v3 TCP stream by a local proxy (`bench/proxy.py`) as **network turnarounds** (each client→server write burst that begins after server bytes have arrived, post-startup). We never inject fake sleep delays: `RTTs × your DB ping` gives the network floor delta, though on sub-millisecond localhost links client CPU can outweigh 1–2 extra RTTs (measure on your real link for exact crossover).
2. **Client CPU instructions retired** — read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (capturing **both** Python bytecode and native Rust/C extensions: `pgdorm-wire`, `asyncpg`, `psycopg_c`, SQLAlchemy Cython, Pydantic core). On Linux, `bench/metrics.py` falls back to `time.process_time_ns()`. Instruction counts show low-single-digit IQR jitter (~1–2% on bulk workloads, up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->3.6%<!-- /dorm:benchval --> on the 4-row checkout).
3. **PostgreSQL server execution time (`Server ms`)** — measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`, avoiding nested `COPY (SELECT ...)` double-counting) outside client CPU/time brackets so work moved onto PostgreSQL (`UNNEST`, `MERGE`, `ANALYZE`) stays visible alongside client CPU.
4. **Memory in a strictly separate pass** — `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured separately from CPU/time. (Note: `tracemalloc` measures Python heap only; native Rust/C buffers live outside it.)
5. **SQL shape stability** — counted directly from `Parse` (`P`) and `Query` (`Q`) wire frames across 5 varying batch sizes and 5 varying `IN` / `= ANY($1)` list lengths.
6. **Localhost wall-clock time (`ms`)** — median of 11 runs after 3 warmups; spreads report **IQR (`Q3 − Q1`)**, not standard deviation.

### Fairness rules

- **Idiomatic ORM paths** — every peer uses its own idiomatic ORM query builder (`insert().values()`, `bulk_create()`, `selectinload()`, `prefetch_related()`, `.values()`/`.dicts()`, `on_conflict()`), falling back to minimal `set_config` calls only where an ORM has no typed RLS helper and using driver/ORM-safe batch chunking where required.
- **Correctness asserted on every iteration** — row counts, foreign keys, JSON schemas, Polars shapes, and sorted `(action, sku, old_rate, new_rate)` merge deltas are verified outside the measured window.
- **Native sync paths respected** — Django ORM (`CONN_MAX_AGE=None`, `psycopg` v3) and Peewee (`psycopg` v3) run directly without artificial `sync_to_async` thread-hop overhead.

### Recorded environment snapshot

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 50,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 20,000 DuckDB Reverse ETL · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.8.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **SQLDataclass** `0.4.3` (psycopg3 (sync)) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-12-02T14:11:52+00:00` · rev `tmtmknzymrxo/f246a26df86c`
<!-- /dorm:bench -->

---

## Beyond speed: PostgreSQL-native capabilities

Performance is only half of what single-database specialization unlocks. Many of `pgdorm`'s core features are **first-class typed primitives** that general multi-database ORMs either cannot model or must drop down to raw SQL for:

| Capability | `pgdorm` (100% PostgreSQL) | General multi-DB Python ORMs |
| :--- | :--- | :--- |
| **1-RTT multi-statement pipelines** (`BEGIN` + DML + `currval` + `COMMIT`) | Native (`tx.pipeline(commit=True)`) | Not exposed by the ORM (driver-level pipeline mode in `psycopg` 3) |
| **`MERGE … RETURNING OLD/NEW` + `pg_temp` staging** | Native 1-RTT (`pipe.stage()` + `pg.merge()`) | Select + Python diff + bulk write, or raw SQL |
| **Temporal `PRIMARY KEY (… WITHOUT OVERLAPS)`** | Native (`pg.TemporalPrimaryKey`) | `EXCLUDE USING gist` constraint (no temporal PK/FK) |
| **`VIRTUAL` generated columns & `uuidv7()`** | Native (`pg.generated(..., virtual=True)`, `pg.uuidv7()`) | Dialect options (`Computed(persisted=False)`) or client-side UUIDs |
| **Zero-hydration wire JSON (`pool.json()`)** | Native (encoded directly from PG binary rows in Rust) | Hydrate rows/dicts + Python serializer |
| **Arrow C Stream handoff (`COPY BINARY` ↔ Polars/DuckDB)** | Native (`pool.arrow()`, `copy_from_arrow()`, `copy_to_arrow()`) | External drivers (`adbc` / `connectorx`) or ORM row/dict loops |
| **Constant SQL shapes (`UNNEST` + `= ANY($1)`)** | Enforced by compiler (1 prepared statement per query) | Varies; `IN (...)` defaults to N shapes (opt-in `any_()` in SQLAlchemy) |
| **Query-build-time guardrails** (`JoinLintError`, `UnsafeDmlError`, zero raw SQL) | Enforced before the wire | Opt-in linters or runtime surprises |
| **PgBouncer transaction-pooling hygiene** (`local_settings=`, `on_commit="drop"`) | Native, lint-enforced | Manual `SET LOCAL` & session care |

---

## Audit & reproduce it yourself

Every adapter, harness script, and raw measurement lives in [`bench/`](../../bench/README.md).

- **Adapters:** [`pgdorm`](../../bench/adapters/pgdorm_adapter.py) · [`SQLAlchemy 2`](../../bench/adapters/sqlalchemy_adapter.py) · [`SQLModel`](../../bench/adapters/sqlmodel_adapter.py) · [`Django ORM`](../../bench/adapters/django_adapter.py) · [`Tortoise ORM`](../../bench/adapters/tortoise_adapter.py) · [`Piccolo ORM`](../../bench/adapters/piccolo_adapter.py) · [`Peewee`](../../bench/adapters/peewee_adapter.py)
- **Harness:** [`bench/run.py`](../../bench/run.py) · [`bench/worker.py`](../../bench/worker.py) · [`bench/metrics.py`](../../bench/metrics.py) · [`bench/proxy.py`](../../bench/proxy.py) · [`bench/results.json`](../../bench/results.json)

```bash
# Install the optional benchmark dependency group and compile pgdorm in --release mode
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release

# Quick smoke run (~20s across all 8 ORMs on a local testcontainers PostgreSQL)
uv run --no-sync python -m bench.run --scale quick

# Full published run and regenerate charts + tables + mosaic
uv run --no-sync python -m bench.run --scale full --output bench/results.json
uv run --no-sync python tools/docsgen sync
```

Spot an optimization for any peer ORM adapter that stays idiomatic (no raw SQL strings)? Open a merge request against `bench/adapters/` — if a peer gets faster, we'll re-run and publish the updated numbers!

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 5 · Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md) | [★ ORM Benchmarks (A–K) →](orm-benchmarks.md) |
<!-- /dorm:nav -->
