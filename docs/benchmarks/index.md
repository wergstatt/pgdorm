# Benchmarks — What Specialization Buys

<div class="dorm-bscope" markdown="1">
<div class="dorm-bbar-slot"></div>

> [!NOTE]
> **An openly opinionated benchmark.** These workloads measure what committing 100% to **PostgreSQL + Python + Rust** buys: fewer network round trips, lower client CPU and memory overhead, stable query plans, and direct access to PostgreSQL's native capabilities as they evolve.
>
> **This is not a critique of general-purpose ORMs.** Multi-database frameworks make battle-tested trade-offs to support many backends and decades of ecosystem plugins. Here we ask a narrower question: *if you commit to PostgreSQL alone, how much work disappears?* Missing a must-have everyday workload? Please sponsor or contribute your own benchmark in [`bench/`](../../bench/README.md) so we can measure and publish it here.

Hover or focus any bar for exact numbers, or click any tile for the full breakdown and contender implementations extracted from [`bench/adapters/`](../../bench/adapters/__init__.py).

<!-- dorm:bench-mosaic -->
## Everyday OLTP & CRUD

<p class="dorm-bgroup__blurb">Transactions, bulk writes, and slotted row hydration.</p>

<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 01</div>

### [Multi-Statement Transaction](pipeline-tx.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="pipeline_tx">pgdorm 2.5× faster · 1.94 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Multi-Statement Transaction benchmark chart](../assets/art/diagrams/bench-pipeline-tx.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Insert 1 booking + 3 charges + commit: 1-RTT pipeline vs 4–5 RTT peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 02</div>

### [Bulk Insert & Plan Hygiene](bulk-insert.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="bulk_insert">pgdorm 2.4× faster · 17.9 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Bulk Insert & Plan Hygiene benchmark chart](../assets/art/diagrams/bench-bulk-insert.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Insert 5,000 rows and audit SQL shapes across 5 batch sizes and 5 IN/ANY lengths.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 03</div>

### [Bulk OLTP Read & Slotted Memory](bulk-read-oltp.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="bulk_read_oltp">pgdorm 1.8× faster · 8.25 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Bulk OLTP Read & Slotted Memory benchmark chart](../assets/art/diagrams/bench-oltp-read.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Hydrate 5,000 typed ORM instances in order: binary decode CPU and heap/model.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

</div>

## Graphs & APIs

<p class="dorm-bgroup__blurb">Relational graphs, nested JSON endpoints, and zero-hydration wire encoding.</p>

<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 05</div>

### [Parent + Children Graph Load](split-load.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="split_load">pgdorm 1.5× faster · 6.87 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Parent + Children Graph Load benchmark chart](../assets/art/diagrams/bench-split-load.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Load 200 bookings + 2,000 charges with zero N+1 queries and zero Cartesian blowup: `split_load()` vs `selectinload()` / `prefetch_related()`.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 11</div>

### [Deep Multi-Join Stay Graph](deep-join-graph.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="deep_join_graph">pgdorm 2.0× faster · 6.78 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Deep Multi-Join Stay Graph benchmark chart](../assets/art/diagrams/bench-deep-join-graph.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Hydrate 200 active stays across 7 tables (4-hop N:1 chain + 2 parallel 1:N branches): nested `.into()` + `= ANY($1)` pipeline (2 RTT) vs ORM eager loaders.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 04</div>

### [API JSON Endpoint](api-json.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="api_json">pgdorm 1.6× faster · 4.89 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![API JSON Endpoint benchmark chart](../assets/art/diagrams/bench-api-json.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Query 2,000 rows and emit verified UTF-8 JSON bytes ready for HTTP — comparing Rust wire-encoded `pool.json()` and OLTP+Pydantic.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 09</div>

### [Nested Parent + Children JSON API](nested-json-api.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="nested_json_api">pgdorm 1.2× faster · 8.68 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Nested Parent + Children JSON API benchmark chart](../assets/art/diagrams/bench-nested-json.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Return 200 bookings with 2,000 nested charges as UTF-8 JSON bytes — `pg.lateral_jsonb()` + `pool.json()` in 1 RTT vs prefetch + Python encode.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

</div>

## PG Native & Data Pipelines

<p class="dorm-bgroup__blurb">Temp-staged MERGE, multi-tenant RLS, and Arrow COPY bridges to Polars & DuckDB.</p>

<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 07</div>

### [Nightly Feed Merge](staging-merge.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="staging_merge">pgdorm 2.4× faster · 18.9 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Nightly Feed Merge benchmark chart](../assets/art/diagrams/bench-staging-merge.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Sync 1,000 updates + 1,000 new SKUs and return `(action, sku, old_rate, new_rate)` deltas in 1 fused temp-stage + `MERGE … RETURNING OLD/NEW` round trip.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 08</div>

### [Multi-Tenant RLS Request](rls-tenant-query.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="rls_tenant_query">pgdorm 3.4× faster · 1.81 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Multi-Tenant RLS Request benchmark chart](../assets/art/diagrams/bench-rls-tenant.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Switch role + `app.tenant_id` via transaction-local settings, run an RLS-enforced SELECT + UPDATE RETURNING, and commit in 1 PgBouncer-safe RTT.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 06</div>

### [PostgreSQL ↔ Polars Bridge](arrow-polars.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="arrow_polars">pgdorm 4.2× faster · 63.3 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![PostgreSQL ↔ Polars Bridge benchmark chart](../assets/art/diagrams/bench-arrow-polars.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Export 20,000 rows into Polars and ingest 20,000 rows back into PostgreSQL — Rust `COPY BINARY` + Arrow C Stream vs row/dict loops.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 10</div>

### [Reverse ETL via DuckDB](reverse-etl-duckdb.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="reverse_etl_duckdb">pgdorm 1.7× faster · 33.0 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Reverse ETL via DuckDB benchmark chart](../assets/art/diagrams/bench-reverse-etl.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Extract 10,000 events into in-process DuckDB, aggregate 200 summary buckets, and merge curated results back into PostgreSQL via Arrow + `COPY BINARY`.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

</div>

## The Multi-Step Workflow

<p class="dorm-bgroup__blurb">Network-dominant workflows: pipelineable 2-wave vs strictly serial 6-hop chains.</p>

<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 14</div>

### [Check-In & Billing Workflow](workflow-checkin.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="workflow_checkin">pgdorm 3.0× faster · 3.70 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Check-In & Billing Workflow benchmark chart](../assets/art/diagrams/bench-workflow-checkin.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">3 independent reads → Python billing rules → 6 writes + commit: 2-RTT pipelined waves vs 9–10 RTT sequential peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 15</div>

### [Sequential Chain Escalation](workflow-escalation.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok" data-bench-pill="workflow_escalation">pgdorm 1.3× faster · 8.23 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Sequential Chain Escalation benchmark chart](../assets/art/diagrams/bench-workflow-escalation.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">5 strictly data-dependent lookup hops → Python policy → write + commit: 6 RTTs (pipelined final write) vs 8–10 RTTs — showing the network floor.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

</div>

## Honest Trade-Offs

<p class="dorm-bgroup__blurb">Everyday cases where stateless architecture or ad-hoc AST compilation costs more.</p>

<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 12</div>

### [Single-Row Ad-Hoc Point Lookup](point-lookup.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--warn" data-bench-pill="point_lookup">Peewee 1.1× faster · pgdorm 1.50 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Single-Row Ad-Hoc Point Lookup benchmark chart](../assets/art/diagrams/bench-point-lookup.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">1 single-row PK lookup with a fresh ad-hoc query (no `pg.prepare()`): measures per-call AST compilation cost vs lightweight peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 13</div>

### [Repeated-PK Service Lookups](identity-map-read.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--warn" data-bench-pill="identity_map_read">SQLAlchemy 2 2.8× faster · pgdorm 108 ms</span></div>

<div class="dorm-tile__chart" markdown="1">
![Repeated-PK Service Lookups benchmark chart](../assets/art/diagrams/bench-identity-map.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">3 layered service helpers fetching the same 30 PKs in one transaction: stateless `pgdorm` (90 DB reads) vs Identity Map ORMs (30 DB reads + RAM cache).</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile dorm-tile--warn dorm-tile--summary" markdown="1">
<div class="dorm-tile__kicker">Honest Trade-Offs · Architecture Summary</div>

### [Where pgdorm Does Not Win](trade-offs.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--warn">4 deliberate trade-offs</span></div>

<ul class="dorm-tile__list">
<li><strong>No Identity Map:</strong> repeated PK reads in one tx hit PG; pass loaded rows or batch with <code>in_any()</code>.</li>
<li><strong>Ad-hoc single-row AST cost:</strong> fresh single-row builders pay compilation overhead; use <code>pg.prepare()</code> on hot paths.</li>
<li><strong>Native Rust / Arrow buffers:</strong> zero-copy buffers live outside Python <code>tracemalloc</code> heap metrics.</li>
<li><strong>Server-side JSONB work:</strong> <code>lateral_jsonb()</code> moves serialization CPU from Python onto PostgreSQL.</li>
</ul>

<div class="dorm-tile__cta" aria-hidden="true">Read all honest trade-offs &amp; remedies →</div>
</article>

</div>
<!-- /dorm:bench-mosaic -->
</div>

---

## External Suite

Independent upstream throughput (`rows/sec`, higher is better) and transitive install footprint (`MiB`, lower is better) — kept separate from the duration/RTT/instruction toggle above.

<div class="dorm-mosaic" markdown="1">
<!-- dorm:bench-orm-tile -->
<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">External Suite · 33 Workloads</div>

### [External ORM Benchmarks (11 Ops × 3 Models)](orm-benchmarks.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">Higher rows/s is better</span><span class="dorm-pill dorm-pill--ok">pgdorm: 35.8k / 101k (pipe)</span><span class="dorm-pill dorm-pill--muted">Best peer (Tortoise ORM): 27.8k</span></div>

<div class="dorm-tile__chart" markdown="1">
![tortoise/orm-benchmarks overall geometric mean rows/sec chart](../assets/art/diagrams/bench-orm-benchmarks.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Runs the verbatim upstream `tortoise/orm-benchmarks` suite alongside `pgdorm` on PostgreSQL — measuring throughput in rows/sec (higher is better) across 33 CRUD workloads.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open 4 breakdown charts &amp; raw tables →</div>
</article>
<!-- /dorm:bench-orm-tile -->

<!-- dorm:bench-footprint-tile -->
<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">External Suite · Dependency Hygiene</div>

### [Package & Wheel Footprint (8 ORMs)](package-footprint.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">Lower MiB is better</span><span class="dorm-pill dorm-pill--ok">pgdorm: 1.97 MiB wheel · 4.09 MiB unpacked</span><span class="dorm-pill dorm-pill--muted">Smallest wheel: Tortoise ORM (1.19 MiB)</span></div>

<div class="dorm-tile__chart" markdown="1">
![Package and wheel download footprint across 8 Python ORMs](../assets/art/diagrams/bench-footprint-wheel.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Compares compressed `.whl` downloads, unpacked site-packages bytes, and transitive package counts for the required PostgreSQL install across all 8 ORMs + drivers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open wheel &amp; disk breakdown + full package lists →</div>
</article>
<!-- /dorm:bench-footprint-tile -->
</div>

---

## How we measure (deterministic first, wall-clock second)

Wall-clock milliseconds fluctuate with OS load, turbo boost, and Docker networking. Every benchmark runs each ORM in its **own isolated subprocess** (`bench/worker.py`) and leads with hardware and protocol-structural counters:

1. **Interactive Total Duration (`Client CPU + PG Server + RTTs × latency`)** — use the sticky toggle above to switch between **Total Duration** at **Localhost (`0 ms`)**, **One-Zone (`1 ms/RTT`)**, and **Remote (`10 ms/RTT`)**, or flip directly to raw **Hardware Instructions** and **Wire Round-Trips**. Every bar uses three distinct shadings (**solid** = Client CPU, **45° hatch** = PG Server, **dotted** = Network) and reveals exact numbers on hover or keyboard focus.
2. **Exact wire round trips (RTTs) & bytes** — counted objectively off the PostgreSQL v3 TCP stream by a local proxy (`bench/proxy.py`) as **network turnarounds** (each client→server write burst that begins after server bytes have arrived, post-startup). We never inject fake sleep delays during measurement: the `0 / 1 / 10 ms` latency toggle multiplies measured RTTs against clean Client CPU + PG Server execution times so the network crossover stays exact.
3. **Client CPU instructions retired** — read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (capturing **both** Python bytecode and native Rust/C extensions: `pgdorm-wire`, `asyncpg`, `psycopg_c`, SQLAlchemy Cython, Pydantic core). On Linux, `bench/metrics.py` falls back to `time.process_time_ns()`. Instruction counts show low-single-digit IQR jitter (~1–2% on bulk workloads, up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->2.8%<!-- /dorm:benchval --> on the 4-row checkout).
4. **PostgreSQL server execution time (`Server ms`)** — measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`, avoiding nested `COPY (SELECT ...)` double-counting) outside client CPU/time brackets so work moved onto PostgreSQL (`UNNEST`, `MERGE`, `ANALYZE`) stays visible alongside client CPU.
5. **Memory in a strictly separate pass** — `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured separately from CPU/time. (Note: `tracemalloc` measures Python heap only; native Rust/C buffers live outside it.)
6. **SQL shape stability** — counted directly from `Parse` (`P`) and `Query` (`Q`) wire frames across 5 varying batch sizes and 5 varying `IN` / `= ANY($1)` list lengths.
7. **Localhost wall-clock time (`ms`)** — median of 7 runs after 2 warmups; spreads report **IQR (`Q3 − Q1`)**, not standard deviation.

### Fairness rules

- **Idiomatic ORM paths** — every peer uses its own idiomatic ORM query builder (`insert().values()`, `bulk_create()`, `selectinload()`, `prefetch_related()`, `.values()`/`.dicts()`, `on_conflict()`), falling back to minimal `set_config` calls only where an ORM has no typed RLS helper and using driver/ORM-safe batch chunking where required.
- **Correctness asserted on every iteration** — row counts, foreign keys, JSON schemas, Polars shapes, and sorted `(action, sku, old_rate, new_rate)` merge deltas are verified outside the measured window.
- **Native sync paths respected** — Django ORM (`CONN_MAX_AGE=None`, `psycopg` v3) and Peewee (`psycopg` v3) run directly without artificial `sync_to_async` thread-hop overhead.

### Recorded environment snapshot

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 20,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 10,000 DuckDB Reverse ETL · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.13.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **SQLDataclass** `0.4.3` (psycopg3 (sync)) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-12-03T18:46:57+00:00` · rev `oylzzpwwvqly/cf016ebf0a75`
<!-- /dorm:bench -->

---

## Benchmark Schema Projection

All 8 ORMs execute against the exact same PostgreSQL 18 schema — a simplified **benchmark projection** of the canonical Elephant Dormitory model documented in the [Schema Reference](../story/schema_reference.md).

The 8-table Stay Graph (`region`, `dormitory`, `room`, `guest`, `booking`, `room_assignment`, `charge`, `payment`) and the focused microbenchmark tables (`door_event`, `checkout_booking`, `checkout_charge`, `rate_feed`, `front_desk_note`, `revenue_summary`) use the same table names, primary-key names, foreign-key direction (`room_assignment.booking_id → booking.booking_id`), and column names as the canonical model, while intentionally omitting PostgreSQL-18-specific features that general-purpose peer ORMs cannot express identically:

| Canonical Dormitory feature | Benchmark projection | Why it is omitted in the projection |
| :--- | :--- | :--- |
| `TypeTable` + `IntEnum` FK lookups | Plain `INTEGER` lookup codes (`loyalty_tier_id`, `status_id`, `payment_method_id`) | Peer ORMs do not have `TypeTable` catalog sync; integer codes preserve identical row widths and query plans without string enums. |
| Temporal `PRIMARY KEY (room_id, stay WITHOUT OVERLAPS)` & `Range[date]` | Surrogate `room_assignment_id` + `assigned_label` | PostgreSQL 18 temporal PKs and `daterange` exclusion constraints have no portable equivalent across the 7 peer ORMs. |
| Single-Table / Class-Table Inheritance (`Payment` STI, `Task` CTI) | Flat `payment` table | Keeps every ORM's hydration and join graph strictly comparable without framework-specific polymorphism overhead. |
| `VIRTUAL` generated columns (`Guest.full_name`) | Plain `first_name` + `last_name` columns | PostgreSQL 18 `GENERATED ALWAYS AS (...) VIRTUAL` is not uniformly supported by peer DDL generators. |

<!-- dorm:erd bench -->
[![Entity-relationship diagram of the benchmark Dormitory projection, generated by pg.to_svg_erd()](../assets/erd/schema_bench.svg)](../assets/erd/schema_bench.svg)
<!-- /dorm:erd -->

---

## Beyond speed: PostgreSQL-native capabilities

Performance is only half of what single-database specialization unlocks. Many of `pgdorm`'s core features are **first-class typed primitives** that general multi-database ORMs either cannot model or must drop down to raw SQL for:

| Capability | `pgdorm` (100% PostgreSQL) | General multi-DB Python ORMs |
| :--- | :--- | :--- |
| **1-RTT multi-statement pipelines** (`BEGIN` + DML + `currval` + `COMMIT`) | Native (`tx.pipeline(commit=True)`) | Not exposed by the ORM (driver-level pipeline mode in `psycopg` 3) |
| **`MERGE … RETURNING OLD/NEW` + `pg_temp` staging** | Native 1-RTT (`pipe.stage()` + `pg.merge()`) | Select + Python diff + bulk write, or raw SQL |
| **Temporal `PRIMARY KEY (… WITHOUT OVERLAPS)`** | Native (`pg.TemporalPrimaryKey`) | `EXCLUDE USING gist` constraint (no temporal PK/FK) |
| **`VIRTUAL` generated columns & `uuidv7()`** | Native (`pg.generated()` + `__generated__`, `pg.uuidv7()`) | Dialect options (`Computed(persisted=False)`) or client-side UUIDs |
| **Zero-hydration wire JSON (`pool.json()`)** | Native (encoded directly from PG binary rows in Rust) | Hydrate rows/dicts + Python serializer |
| **Arrow C Stream handoff (`COPY BINARY` ↔ Polars/DuckDB)** | Native (`pool.arrow()`, `copy_from_arrow()`, `copy_to_arrow()`) | External drivers (`adbc` / `connectorx`) or ORM row/dict loops |
| **Constant SQL shapes (`UNNEST` + `= ANY($1)`)** | Enforced by compiler (1 prepared statement per query) | Varies; `IN (...)` defaults to N shapes (opt-in `any_()` in SQLAlchemy) |
| **Query-build-time guardrails** (`JoinLintError`, `UnsafeDmlError`, zero raw SQL) | Enforced before the wire | Opt-in linters or runtime surprises |
| **PgBouncer transaction-pooling hygiene** (`local_settings=`, `OnCommit.DROP`) | Native, lint-enforced | Manual `SET LOCAL` & session care |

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
| [← Chinook (Media Store)](../assimilation/corpora/chinook.md) | [1 · Multi-Stmt Tx →](pipeline-tx.md) |
<!-- /dorm:nav -->
