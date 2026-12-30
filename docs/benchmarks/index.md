# Benchmarks — What Specialization Buys

<div class="dorm-bscope" markdown="1">

> [!NOTE]
> **The pure-Python antidote to "oxidize everything" ORMs — measured live across 7 Python ORMs and 22 workloads on PostgreSQL 19.0.** Multi-database ORMs make battle-tested trade-offs to support many backends and decades of ecosystem plugins. This suite tests a sharper thesis: *database latency was never bottlenecked on Python formatting SQL strings — rewriting an ORM core behind a Rust FFI boundary still pays every network round trip and chatty query pattern.* Even with peer adapters tuned to their sharpest zero-raw-SQL idioms (including `AUTOCOMMIT`, `func.unnest`, writable CTEs, `LATERAL`, and `func.json_agg` in SQLAlchemy Core / SQLModel / SQLDataclass), pure-Python `pgdorm` (`py3-none-any`, zero FFI walls) achieves **18 of 20** single-client wire RTT wins or ties (**5 of 20** strictly fewer RTTs than every peer — `rls_tenant_query`, `deep_join_graph`, `workflow_checkin`, `workflow_escalation`, and `stream_export`), **15 of 20** lowest peak Python heap scores (and lowest retained OLTP memory at `388 B/row`), beats Rust-backed **Oxyde** in **18 of 19** available workloads on `0 ms` localhost and **19 of 19** at both `1 ms/RTT` One-Zone and `10 ms/RTT` Remote, beats **Django ORM** in **20 of 20** and **Iceaxe** in **17 of 19** at `1 ms/RTT` and `10 ms/RTT`, and beats hand-tuned **SQLDataclass**, **SQLAlchemy 2**, and **SQLModel** in **16–17 of 20** workloads at `1 ms/RTT` One-Zone (**15–16 of 20** at `10 ms/RTT` Remote). On the two real-latency concurrent load benchmarks over a separate-process `1 ms` delayed wire proxy, `pgdorm` wins **2 of 2**: **`323 ops/s`** (`1.6×–4.4×` faster than peers) under hot `FOR UPDATE` row-lock contention and **`1,710 ops/s`** (`3.3×–5.9×` faster than peers) on an 8-query dashboard shared by 40 clients across a 10-connection pool.
>
> Use the interactive controls below to switch between **Total Duration** (an analytical model over proxy-counted wire RTTs across Localhost, One-Zone, and Remote latencies), **Hardware Instructions**, **Wire Round-Trips**, and **Peak Py Memory** (`tracemalloc` Retained + Transient Python heap), or **sort workload tiles** by canonical order or geometric-mean peer ratio vs `pgdorm` (`Best Lead` / `Tightest`). Click any tile to inspect the full metrics table, everyday-ORM vs hand-tuned peer context where applicable, and side-by-side contender implementations extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py). All 22 runtime workloads run on **PostgreSQL 19.0**.

## Workloads

<div class="dorm-bbar-slot"></div>

<!-- dorm:bench-mosaic -->
<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 01</div>

### [Multi-Statement Transaction](pipeline-tx.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Multi-Statement Transaction benchmark chart](../assets/art/diagrams/bench-pipeline-tx.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Insert 1 booking + 3 charges + commit: 1-RTT `tx.pipeline()` vs 1-RTT SA Core writable CTEs and 4–6 RTT ORM peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 02</div>

### [Bulk Insert & Plan Hygiene](bulk-insert.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Bulk Insert & Plan Hygiene benchmark chart](../assets/art/diagrams/bench-bulk-insert.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Insert 5,000 rows and audit SQL shapes across 5 batch sizes and 5 IN/ANY lengths.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 03</div>

### [Bulk Update (UNNEST)](bulk-update.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Bulk Update (UNNEST) benchmark chart](../assets/art/diagrams/bench-bulk-update.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Update 2,000 existing rows by PK in 1 constant-shape `UPDATE … FROM UNNEST` statement (`pgd.update_many`) vs SA Core `UNNEST` and 3–6 RTT executemany/bulk_update peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 04</div>

### [Bulk OLTP Read & Slotted Memory](bulk-read-oltp.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Bulk OLTP Read & Slotted Memory benchmark chart](../assets/art/diagrams/bench-oltp-read.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Hydrate 5,000 typed ORM instances in order: binary decode CPU and heap/model.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 05</div>

### [Single-Row Point Lookup](point-lookup.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Single-Row Point Lookup benchmark chart](../assets/art/diagrams/bench-point-lookup.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">1 single-row PK lookup: compares `pgd.prepare()` (1 RTT) and fresh ad-hoc AST compilation against lightweight Python peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 06</div>

### [Keyset Pagination](keyset-pagination.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Keyset Pagination benchmark chart](../assets/art/diagrams/bench-keyset-pagination.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Walk 10 pages of 50 rows with composite `(recorded_at DESC, door_event_id DESC)` keyset cursors (`Select.seek_after` + `pgd.prepare()`) vs peer tuple/OR filters.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 07</div>

### [Deep Multi-Join Stay Graph](deep-join-graph.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Deep Multi-Join Stay Graph benchmark chart](../assets/art/diagrams/bench-deep-join-graph.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Hydrate 200 active stays across 7 tables (4-hop N:1 chain + 2 parallel 1:N branches): nested `.into()` + `= ANY($1)` pipeline (2 RTT) vs ORM eager loaders.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 08</div>

### [M:N Junction & Nested Pydantic DTO](nested-m2m-api.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![M:N Junction & Nested Pydantic DTO benchmark chart](../assets/art/diagrams/bench-nested-m2m.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Hydrate 200 confirmed bookings across 6 tables including an M:N `through=` companion junction straight into nested Pydantic v2 DTOs in 1 RTT.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 09</div>

### [Latest per Group (DISTINCT ON)](distinct-on-latest.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Latest per Group (DISTINCT ON) benchmark chart](../assets/art/diagrams/bench-distinct-on.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Hydrate the latest tariff quote for each of 1,000 sites across 20,000 rows: 4-line `Select.distinct()` (1 RTT) vs peer `DISTINCT ON` hydration.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 10</div>

### [Nested Parent + Children JSON API](nested-json-api.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Nested Parent + Children JSON API benchmark chart](../assets/art/diagrams/bench-nested-json.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Return 200 bookings with 2,000 nested charges as UTF-8 JSON bytes — 1-RTT decorrelated CTE `Select.include().into()` + `pool.json()` (`JsonMode.SERVER`) vs SA Core/Django `json_agg` and multi-RTT prefetch peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 20</div>

### [2-Level Nested Top-N per Parent](nested-top-n.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![2-Level Nested Top-N per Parent benchmark chart](../assets/art/diagrams/bench-nested-top-n.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Fetch 50 guests with their latest 3 bookings (out of 200 each) and 5 charges per booking in 1 RTT via 2-level `pgd.include(..., limit=3)` vs LATERAL & Window peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 11</div>

### [Native Binary COPY Ingest](copy-ingest.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Native Binary COPY Ingest benchmark chart](../assets/art/diagrams/bench-copy-ingest.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Stream 20,000 rows straight into PostgreSQL via 1-line `pool.copy_in()` binary COPY — cutting total CPU 1.5× and wall time ~1.8× even vs 1-RTT `UNNEST` INSERT peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 12</div>

### [Nightly Feed Merge](staging-merge.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Nightly Feed Merge benchmark chart](../assets/art/diagrams/bench-staging-merge.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Sync 1,000 updates + 1,000 new SKUs and return `(action, sku, old_rate, new_rate)` deltas in 1 fused temp-stage + `MERGE … RETURNING OLD/NEW` round trip.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 13</div>

### [PG 19 ON CONFLICT DO SELECT](get-or-create-batch.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![PG 19 ON CONFLICT DO SELECT benchmark chart](../assets/art/diagrams/bench-get-or-create.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Idempotently insert-or-fetch 500 SKUs (80% existing) with zero dead-tuple bloat: 3-line PG 19 `on_conflict_do_select()` (1 RTT) vs 1-RTT `DO NOTHING` CTEs and 4–5 RTT insert+select peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 14</div>

### [Multi-Tenant RLS Request](rls-tenant-query.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Multi-Tenant RLS Request benchmark chart](../assets/art/diagrams/bench-rls-tenant.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Switch role + `app.tenant_id` via transaction-local settings, run an RLS-enforced SELECT + UPDATE RETURNING, and commit in 1 PgBouncer-safe RTT.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 15</div>

### [Rich PostgreSQL Types Codec](rich-types-codec.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Rich PostgreSQL Types Codec benchmark chart](../assets/art/diagrams/bench-rich-types.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Round-trip 1,000 rows of `UUID`, `TEXT[]` arrays, `TIMESTAMPTZ`, and typed Pydantic `JSONB` payloads via binary COPY + slotted binary decoding.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 19</div>

### [Streaming Large Export](stream-export.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Streaming Large Export benchmark chart](../assets/art/diagrams/bench-stream-export.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Stream 100,000 rows in bounded memory with time-to-first-batch: 1-RTT chunked `pool.stream()` vs server-side cursor peers (`not available` where absent).</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 16</div>

### [SKIP LOCKED Job Queue Claim](work-queue-claim.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![SKIP LOCKED Job Queue Claim benchmark chart](../assets/art/diagrams/bench-work-queue.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Atomically claim 10 pending tasks via `WITH … FOR UPDATE SKIP LOCKED` + `UPDATE … RETURNING` in 1 single RTT vs 1-RTT SA Core CTEs and 4–5 RTT transaction loops.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 17</div>

### [Check-In & Billing Workflow](workflow-checkin.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Check-In & Billing Workflow benchmark chart](../assets/art/diagrams/bench-workflow-checkin.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">3 independent reads → Python billing rules → 6 writes + commit inside one transaction: 2-RTT pipelined waves vs 4–12 RTT peers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 18</div>

### [Sequential Chain Escalation](workflow-escalation.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Sequential Chain Escalation benchmark chart](../assets/art/diagrams/bench-workflow-escalation.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">5 strictly data-dependent lookup hops → Python policy → write + commit: 6 RTTs (pipelined final write) vs 8–11 RTTs — showing the network floor.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open breakdown &amp; 7 contender implementations →</div>
</article>

</div>
<!-- /dorm:bench-mosaic -->
</div>

---

## Concurrency & Real-Latency Load

Multi-client throughput (`ops/s`, higher is better) and `p50`/`p95` tail latency measured directly through a **separate-process delayed TCP proxy** (`bench/proxy_proc.py`) with real `0 ms` and `1 ms` packet delay (verified with a live `SELECT 1` ping) — kept separate from the analytical single-client latency slider above.

<!-- dorm:bench-load-mosaic -->
<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 21 · Real-Latency Load</div>

### [Contended Row Lock (FOR UPDATE)](contended-booking.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![Contended Row Lock (FOR UPDATE) throughput chart](../assets/art/diagrams/bench-contended-booking.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">16 parallel clients updating the same hot stock row (`FOR UPDATE` → Python pricing → writes + commit) under real 0 ms & 1 ms delay: shorter lock hold = higher ops/s.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open load breakdown &amp; 7 contender implementations →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Workload 22 · Real-Latency Load</div>

### [8-Query Dashboard Under Load](dashboard-queries.md){ .dorm-tile__link }

<div class="dorm-tile__chart" markdown="1">
![8-Query Dashboard Under Load throughput chart](../assets/art/diagrams/bench-dashboard-queries.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">40 clients sharing a 10-connection pool at real 1 ms delay running 8 independent indexed queries: 1-RTT single-conn `pool.pipeline()` vs sequential & `asyncio.gather`.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open load breakdown &amp; 7 contender implementations →</div>
</article>

</div>
<!-- /dorm:bench-load-mosaic -->

---

## Trade-Offs & Design Choices

Single-database specialization and statelessness are deliberate engineering choices with concrete trade-offs:

- **Stateless by design (no hidden Identity Map):** `pgdorm` never silently caches rows across calls inside a transaction, eliminating stale-object bugs and implicit flushes. When multiple layers need the same rows, load them once with `in_any()` in 1 RTT and pass the slotted objects explicitly.
- **Loopback & single-statement CPU crossover vs Cython/Rust drivers and SA Core:** On `0 ms` localhost or single-statement `AUTOCOMMIT` CTEs, Cython-compiled `Iceaxe` (`asyncpg`), Rust-backed `Oxyde`, or hand-assembled SQLAlchemy Core (`SQLDataclass`/`SQLAlchemy 2`/`SQLModel`) can edge ahead on per-call client CPU before multi-statement transactions, binary `COPY`, slotted hydration, or real network latency (`1 ms/RTT`) shift the advantage to `pgdorm`; hoist `pgd.prepare()` on hot single-row and keyset-paginated paths.
- **Zero-hydration nested JSON (`Select.include().into()` + `pool.json()`):** Passing declarative `Select.include().into(Dto)` straight to `pool.json()` (default `JsonMode.SERVER`) compiles a decorrelated materialized CTE + grouped `json_agg(json_build_object(...))` directly in PostgreSQL, streaming ready-to-send UTF-8 JSON bytes in **1 RTT** with minimal Python heap (`JsonMode.CLIENT` available as explicit opt-in) (Workload 10).

Read the full architectural discussion and remedies in **[Trade-Offs & Design Choices](trade-offs.md)**.

---

## Install Footprint

Transitive wheel download and on-disk install footprint (`MiB`, lower is better) — kept separate from the runtime toggle above. This section compares all **7 Python ORMs** and their required PostgreSQL driver closures.

<div class="dorm-mosaic dorm-mosaic--single" markdown="1">
<!-- dorm:bench-footprint-tile -->
<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Install Footprint · Dependency Hygiene</div>

### [Package & Wheel Footprint (7 Python ORMs)](package-footprint.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">Lower MiB is better</span><span class="dorm-pill dorm-pill--ok">pgdorm: 9.35 MiB wheel · 27.13 MiB unpacked</span><span class="dorm-pill dorm-pill--muted">Smallest wheel: SQLAlchemy 2 (3.36 MiB)</span></div>

<div class="dorm-tile__chart" markdown="1">
![Package and wheel download footprint across 7 Python ORMs](../assets/art/diagrams/bench-footprint-wheel.svg)
</div>

<p class="dorm-tile__blurb" markdown="span">Compares compressed `.whl` downloads, unpacked site-packages bytes, and transitive package counts for the required PostgreSQL install across all 7 Python ORMs + drivers.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open wheel &amp; disk breakdown + full package lists →</div>
</article>
<!-- /dorm:bench-footprint-tile -->
</div>

---

## How we measure (deterministic first, wall-clock second)

Wall-clock milliseconds fluctuate with OS load, turbo boost, and Docker networking. Every benchmark runs each ORM in its **own isolated subprocess** (`bench/worker.py`) and leads with hardware and protocol-structural counters:

1. **Interactive Total Duration, Instructions, RTTs & Peak Py Memory** — use the sticky toggle above to switch between **Total Duration** (`Client CPU + PG Server + RTTs × latency`) at **Localhost (`0 ms`)**, **One-Zone (`1 ms/RTT`)**, and **Remote (`10 ms/RTT`)**, flip directly to **Hardware Instructions**, **Wire Round-Trips**, and **Peak Py Memory** (`tracemalloc` **solid** = Retained Py Heap, **45° hatch** = Transient Peak), or reorder tiles by geometric-mean peer ratio vs `pgdorm`. In Duration and Instructions views, bars use three distinct shadings (**solid** = Client CPU, **45° hatch** = PG Server, **dotted** = Network) and reveal exact numbers on hover or keyboard focus.
2. **Exact wire round trips (RTTs) & bytes (analytical single-client vs real-delay load)** — counted objectively off the PostgreSQL v3 TCP stream by a local proxy (`bench/proxy.py`) as **network turnarounds** (each client→server write burst that begins after server bytes have arrived, post-startup). Single-client workloads (1–20) never inject sleep delays during timing so the `0 / 1 / 10 ms` latency slider multiplies measured RTTs cleanly against Client CPU + PG Server times. Concurrent load workloads (21–22) run directly through a **separate-process delayed TCP proxy** (`bench/proxy_proc.py`, `bench/load.py`) injecting real `0 ms` and `1 ms` packet delay (verified with a live `SELECT 1` ping) so lock-hold serialization and pool queueing are measured empirically rather than projected.
3. **Client CPU instructions retired** — read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (capturing **both** Python bytecode and native extensions across contenders: pure-Python `pgdorm`, `asyncpg`, `psycopg_c`, SQLAlchemy Cython, `oxyde-core`, Pydantic core). On Linux, `bench/metrics.py` falls back to `time.process_time_ns()`. Instruction counts show low-single-digit IQR jitter (~1–2% on bulk workloads, up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->2.9%<!-- /dorm:benchval --> on the 4-row checkout).
4. **PostgreSQL server execution time (`Server ms`)** — measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`, avoiding nested `COPY (SELECT ...)` double-counting) outside client CPU/time brackets so work moved onto PostgreSQL (`UNNEST`, `MERGE`, `ANALYZE`, `LATERAL`) stays visible alongside client CPU.
5. **Memory in a strictly separate pass** — `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured separately from CPU/time. (Note: `tracemalloc` measures Python heap only; native Rust/C buffers live outside it.)
6. **SQL shape stability** — counted directly from `Parse` (`P`) and `Query` (`Q`) wire frames across 5 varying batch sizes and 5 varying `IN` / `= ANY($1)` list lengths.
7. **Localhost wall-clock time (`ms`)** — median of 7 runs after 2 warmups; spreads report **IQR (`Q3 − Q1`)**, not standard deviation.

### Fairness rules

- **Idiomatic, zero-new-raw-SQL ORM/Core paths** — every peer uses its own typed ORM or SQL Core query builder (including `AUTOCOMMIT`, `func.unnest`, writable CTEs, `func.json_agg`, `selectinload()`, `prefetch_related()`, `.distinct()`, `.with_for_update(skip_locked=True)`, and `.on_conflict_do_nothing()`), with library-safe batch chunking where required. The only raw-SQL exceptions in measured workloads are: (1) minimal `SELECT set_config(...)` calls on `rls_tenant_query` for `Django ORM`, `Iceaxe`, and `Oxyde` where those ORMs lack a typed `set_config` helper (`SQLAlchemy 2`, `SQLModel`, and `SQLDataclass` use typed `sa.func.set_config`), and (2) three pre-existing `execute_raw` fallbacks retained in `Oxyde` `0.9.0` on `get_or_create_batch`, `work_queue_claim`, and `distinct_on_latest` because Oxyde's Python ORM currently lacks `ON CONFLICT`, `SKIP LOCKED`, and `DISTINCT ON` query-builder APIs.
- **Prepared-statement parity & everyday-ORM context** — static-shape `pgdorm` queries are hoisted once via `pgd.prepare()` (matching peer adapters that hoist compiled SQLAlchemy/SQLModel/SQLDataclass statements at module scope), with fresh ad-hoc AST variants retained alongside on `point_lookup` and `pipeline_tx`. Detail pages on seven high-contrast workloads also include an **Everyday ORM vs Hand-Tuned** comparison for SQLAlchemy 2 and Django ORM (kept strictly off headlines, rankings, and mosaic scores).
- **Correctness asserted on every iteration** — row counts, foreign keys, JSON schemas, latest per-site tariffs, claimed task counts, zero-lost-update stock invariants, and sorted `(action, sku, old_rate, new_rate)` merge deltas are verified outside the measured window.
- **Native sync paths respected** — Django ORM (`CONN_MAX_AGE=None`, `psycopg` v3) runs directly without artificial `sync_to_async` thread-hop overhead.

### Recorded environment snapshot

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 bulk update · 20,000 COPY · 200×10 nested JSON · 10×50 keyset · 1,000u+1,000i merge · 500 DO SELECT · 1,000 rich types · 1,000 DISTINCT ON sites · 100,000 stream export · 50×200 top-N · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.136.0` (psycopg[binary] (libpq)) · **SQLDataclass** `0.4.3` (asyncpg) · **Oxyde** `0.9.0` (oxyde-core (sqlx)) · **Iceaxe** `0.18.0` (asyncpg + Cython) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-30T03:13:11+00:00` · rev `vmvlnssrmkvn/d92aaff08b0a`
<!-- /dorm:bench -->

---

## Benchmark Schema Projection

All 7 ORMs execute against the exact same PostgreSQL 19 schema — a simplified **benchmark projection** of the canonical Elephant Dormitory model documented in the [Dormitory Schema (Full Example)](../reference/dormitory-schema.md).

The 8-table Stay Graph (`region`, `dormitory`, `room`, `guest`, `booking`, `room_assignment`, `charge`, `payment`), M:N companion junction (`booking_companion`), and focused microbenchmark tables (`door_event`, `checkout_booking`, `checkout_charge`, `rate_feed`, `front_desk_note`, `job_task`, `tariff_quote`, `audit_envelope`) preserve the exact table names, primary-key names, and foreign-key directions of the canonical model while intentionally omitting PostgreSQL-specific features that general-purpose peer ORMs cannot express identically:

| Canonical Dormitory feature | Benchmark projection | Why it is omitted in the projection |
| :--- | :--- | :--- |
| `TypeTable` + `IntEnum` FK lookups | Plain `INTEGER` lookup codes (`loyalty_tier_id`, `status_id`, `payment_method_id`) | Peer ORMs do not have `TypeTable` catalog sync; integer codes preserve identical row widths and query plans without string enums. |
| Temporal `UNIQUE (room_id, stay WITHOUT OVERLAPS)` & `Range[date]` | Surrogate `room_assignment_id` + `assigned_label` | PostgreSQL 18+ temporal unique constraints and `daterange` exclusion constraints have no portable equivalent across the peer ORMs. |
| Single-Table Inheritance (`Payment` STI, `Task` STI) | Flat `payment` table | Keeps every ORM's hydration and join graph strictly comparable without framework-specific polymorphism overhead. |
| `VIRTUAL` generated columns (`Guest.full_name`) | Plain `first_name` + `last_name` columns | PostgreSQL 18+ `GENERATED ALWAYS AS (...) VIRTUAL` is not uniformly supported by peer DDL generators. |

<!-- dorm:erd bench -->
<!-- /dorm:erd -->

---

## Beyond speed: PostgreSQL-native capabilities

Performance is only half of what single-database specialization unlocks. Many of `pgdorm`'s core features are **first-class typed primitives** that general multi-database ORMs either cannot model or must drop down to raw SQL for:

| Capability | `pgdorm` (100% PostgreSQL) | General multi-DB Python ORMs |
| :--- | :--- | :--- |
| **1-RTT multi-statement pipelines inside real `BEGIN…COMMIT`** (`BEGIN` + `SET LOCAL` + DML + `currval` + `COMMIT`) | Native (`tx.pipeline(commit=True)`) — saves RTTs on multi-wave workflows & RLS (`1 vs 5–6`, `2 vs 4–12`, `6 vs 8–11`) | Not exposed by ORM sessions; multi-statement transactions must pay separate `BEGIN` / statement / `COMMIT` round trips |
| **Native binary `COPY FROM STDIN`** | Native 1-line (`pool.copy_in()`) — 1.5× lower CPU than even 1-RTT `UNNEST` INSERT | Chunked multi-row `INSERT`, manual `func.unnest` Core `INSERT`, or raw driver `copy()` |
| **PG 19 `ON CONFLICT DO SELECT`** (concurrency-safe, zero bloat) | Native 1-RTT (`on_conflict_do_select()`) — atomic under `READ COMMITTED` | Hand-crafted `DO NOTHING` + `UNION ALL` CTE (1 RTT, `READ COMMITTED` concurrent-insert gap), 2-step `DO NOTHING` + `SELECT` (4–5 RTTs), or dummy `DO UPDATE` bloat |
| **`MERGE … RETURNING OLD/NEW` + `pg_temp` staging** | Native 1-RTT (`pipe.stage()` + `pgd.merge()`) with indexed, `ANALYZE`d temp staging | Multi-branch writable CTE (`SQLAlchemy` Core, no `MERGE` / temp index) or multi-RTT select + Python diff |
| **Time-series `ASOF` lateral joins & `DISTINCT ON`** | Native (`Select.asof_join()`, `Select.distinct()`) | `DISTINCT ON` supported in SA/Django/Iceaxe (missing in Oxyde 0.9); `ASOF` requires manual `.lateral()` or subqueries |
| **Declarative M:N `through=` + nested Pydantic DTOs & wire JSON** | Native 1-RTT (`include(..., through=).into(DTO)` via binary `array_agg`; `pool.json()` `JsonMode.SERVER` default) | Hand-authored multi-CTE `func.json_agg` + `TypeAdapter.validate_json()`, or multi-RTT `selectinload()` + Python validation |
| **Atomic `WITH … FOR UPDATE SKIP LOCKED` job claim** | Native 1-RTT writable CTE (`pgd.with_()`) | Expressible in typed SA Core via `.add_cte()` / `.cte()`; 4–5 RTT transaction loops in Django / Iceaxe / Oxyde |
| **Enforced keyset pagination** | Default (`.seek_after()` enforces unique `ORDER BY`; `.offset(n, reason=...)` requires a reason) | Naive `.offset()` default; manual tuple filters |
| **Temporal `UNIQUE (… WITHOUT OVERLAPS)` & `VIRTUAL` cols** | Native (`pgd.TemporalUnique`, `pgd.generated()`, `pgd.public_id()`) | Dialect-specific DDL or client-side UUIDs |
| **Constant SQL shapes (`UNNEST` + `= ANY($1)`)** | Enforced unconditionally by compiler (`1 / 1` shapes by default) | Opt-in in SQLAlchemy Core (`func.unnest` + `any_()`); `IN (...)` defaults to N shapes in Django / Oxyde |
| **Query-build-time guardrails & PgBouncer RLS** | Enforced before the wire (`JoinLintError`, `pool.as_role()`, `local_settings=`) | Opt-in linters & manual `SET LOCAL` session management |

---

## Why these contenders?

Each of the 7 Python contenders isolates a distinct architectural point in the Python PostgreSQL ORM design space:

| Contender | Stack & Architecture | What it tests against `pgdorm` |
| :--- | :--- | :--- |
| **`pgdorm`** | Pure Python 3.14+/3.15+ + `psycopg[binary]` (`libpq`) 1-RTT pipelining + Pydantic v2 + `__slots__` | Our thesis: what single-database specialization for PostgreSQL 18+ unlocks on top of Python's ecosystem pillars in round trips, memory, and pure-Python transparency. |
| **`SQLDataclass`** | Lightweight `dataclass` models + SQLAlchemy Core (`asyncio` + `asyncpg`) | Lightweight stateless Python dataclass baseline without full Unit-of-Work / Identity Map tracking — isolates SQLAlchemy Core + `asyncpg` vs. `pgdorm`'s 1-RTT pipelining and binary slotted decoding. |
| **`Oxyde`** | PyO3 + Tokio + `sqlx` + MessagePack + Pydantic v2 | Rust-backed Python ORM contender — isolates pure-Python 1-RTT `psycopg` pipelining + `__slots__` vs. custom Rust `sqlx` + MessagePack + Pydantic hydration. |
| **`Iceaxe`** | Python + PostgreSQL-only (`asyncpg` + Pydantic + Cython hydration) | Closest Python + PostgreSQL-only peer — isolates pure-Python 1-RTT `psycopg` pipelining + `__slots__` vs. `asyncpg` + Cython hydration. |
| **`SQLAlchemy 2`** | Python SQL toolkit & Data Mapper (`asyncio` + `asyncpg`) | The gold-standard general-purpose Python ORM and Unit-of-Work / Identity Map baseline. |
| **`SQLModel`** | FastAPI + Pydantic + SQLAlchemy 2 (`asyncio` + `asyncpg`) | The idiomatic FastAPI + Pydantic-backed ORM stack. |
| **`Django ORM`** | Batteries-included ActiveRecord (`psycopg` v3 sync) | The classic synchronous Python ActiveRecord baseline with persistent connections. |

---

## Audit & reproduce it yourself

Every adapter, harness script, and raw measurement lives in [`bench/`](../../bench/README.md).

- **Adapters:** [`pgdorm`](../../bench/adapters/pgdorm_adapter.py) ([PG-native](../../bench/adapters/pg_native_pgdorm.py)) · [`SQLDataclass`](../../bench/adapters/sqldataclass_adapter.py) ([PG-native](../../bench/adapters/pg_native_sqldataclass.py)) · [`Oxyde`](../../bench/adapters/oxyde_adapter.py) ([PG-native](../../bench/adapters/pg_native_oxyde.py)) · [`Iceaxe`](../../bench/adapters/iceaxe_adapter.py) ([PG-native](../../bench/adapters/pg_native_iceaxe.py)) · [`SQLAlchemy 2`](../../bench/adapters/sqlalchemy_adapter.py) · [`SQLModel`](../../bench/adapters/sqlmodel_adapter.py) · [`Django ORM`](../../bench/adapters/django_adapter.py)
- **Harness:** [`bench/run.py`](../../bench/run.py) · [`bench/worker.py`](../../bench/worker.py) · [`bench/metrics.py`](../../bench/metrics.py) · [`bench/proxy.py`](../../bench/proxy.py) · [`bench/proxy_proc.py`](../../bench/proxy_proc.py) · [`bench/load.py`](../../bench/load.py) · [`bench/results.json`](../../bench/results.json)

```bash
# Install the optional benchmark dependency group (no custom native build required)
uv sync --group dev --group docs --group bench

# Quick smoke run across all 7 ORMs on a local testcontainers PostgreSQL 19
uv run --no-sync python -m bench.run --scale quick

# Full published run across 22 workloads x 7 Python ORMs and regenerate charts + tables + mosaic
uv run --no-sync python -m bench.run --scale full --output bench/results.json
uv run --no-sync python tools/docsgen sync
```

Spot an optimization for any peer ORM adapter that stays idiomatic (no raw SQL strings)? Open a merge request against `bench/adapters/` — if a peer gets faster, we'll re-run and publish the updated numbers!

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
|  | [1 · Multi-Stmt Tx →](pipeline-tx.md) |
<!-- /dorm:nav -->
