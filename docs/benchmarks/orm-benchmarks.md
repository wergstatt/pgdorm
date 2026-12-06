# External ORM Benchmarks (`tortoise/orm-benchmarks`)

[← All benchmarks](index.md) · **Runner:** [`bench/orm_benchmarks/run.py`](../../bench/orm_benchmarks/run.py) · **pgdorm adapter:** [`pgdorm_bench.py`](../../bench/orm_benchmarks/pgdorm_bench.py)

## What this benchmark measures (and how to read the charts)

Our main [10 PostgreSQL workloads](index.md) are deliberately opinionated — they measure client CPU instructions and wire round trips (where **lower is better**). To answer *"how does `pgdorm` perform on a standard benchmark written by someone else?"*, we run the well-known third-party **[`tortoise/orm-benchmarks`](https://github.com/tortoise/orm-benchmarks)** suite directly against PostgreSQL.

- **Metric: Throughput in rows per second (`rows/s`) — HIGHER IS BETTER.** Longer bars mean more rows processed per second.
- **33 workloads (3 models × 11 operations):** Every ORM runs the same 11 CRUD operations (**A–K**) across three progressively heavier schemas:
  1. **Test 1 · Simple** (4 columns: `id`, `timestamp`, indexed `level`, indexed `text`).
  2. **Test 2 · Relations** (adds a self-referencing `parent` foreign key and a many-to-many `related` link table).
  3. **Test 3 · Wide** (35 columns: 4 copies each of `FLOAT`, `SMALLINT`, `INT`, `BIGINT`, `VARCHAR`, `TEXT`, `NUMERIC(12,8)`, and `JSONB`, split half defaulted / half nullable).
- **Concurrency:** Async ORMs (`pgdorm`, Tortoise, Piccolo, SQLAlchemy 2 async, SQLModel) run **10 concurrent coroutines** (`CONCURRENTS=10`, upstream's default) with `ITERATIONS=1000`. Synchronous ORMs (Django, Peewee) run sequentially just as upstream configures them.
- **Why Geometric Mean?** Bulk inserts run at 50k–200k rows/s while single-row writes run at 2k–10k rows/s. A plain average would be completely drowned out by bulk scans; the **geometric mean** weights every operation equally on a relative scale.

> [!NOTE]
> **Upstream peer code & licence note.** Rather than rewriting other ORMs ourselves, [`bench/orm_benchmarks/run.py`](../../bench/orm_benchmarks/run.py) clones and executes the **verbatim peer ORM scripts** directly from [`tortoise/orm-benchmarks`](https://github.com/tortoise/orm-benchmarks) so upstream improvements to Tortoise, Piccolo, SQLAlchemy, SQLModel, Django, and Peewee propagate automatically when refreshed.
>
> At the time of writing, `tortoise/orm-benchmarks` does not ship a `LICENSE` file in its repository. We do **not** copy or redistribute upstream peer source files inside `pgdorm`; we only execute their public repository locally to generate the charts below. Our sincere apologies if running and referencing the suite here is unintended — please [open an issue on GitLab](https://gitlab.com/wergstatt/pgdorm/-/issues) and we will promptly adjust or remove it.

---

## 1. Overall Scoreboard (Geometric Mean across all 33 workloads)

![tortoise/orm-benchmarks overall geometric mean rows/sec chart](../assets/art/diagrams/bench-orm-benchmarks.svg)

`pgdorm` runs its idiomatic path throughout: compile-once `pg.prepare()` templates paired with `tx.pipeline(commit=True)` for multi-statement transactions (Ops **B**, **I**, **J**, and **K**) so each transaction flushes in **1 wire round trip** instead of 100–300 sequential round trips.

> [!IMPORTANT]
> **Honest read — where `pgdorm` wins and where peers still beat it:**
>
> - **Where `pgdorm` leads:** Under 10 concurrent coroutines, Tokio multiplexes PostgreSQL I/O cleanly while Rust decodes binary tuples straight into `__slots__`, and `tx.pipeline(commit=True)` collapses in-transaction batches and mutations into 1 RTT — putting `pgdorm` ahead on **overall geometric mean (`101k rows/s` vs `27.8k` best peer)**, **filtered reads (D, E)**, **bulk `UNNEST` inserts (C)**, **random PK lookups (F)**, and **pipelined mutations (I–K)**.
> - **Where Piccolo leads on wide projections:** In **Test 3 (Wide) Op G (Filter dicts)** and **Op H (Filter tuples)**, Piccolo ORM (`185k` / `178k rows/s`) beats `pgdorm` (`120k` / `166k rows/s`) because `asyncpg` materializes dict-like rows directly without a Python `dict(zip(...))` pass.
> - **Two deliberate API notes:** `pgdorm`'s `Journal` model uses its standard `journal_id` PK, and upstream's Op **E** uses `LIMIT 20 OFFSET <random>` (since `pgdorm` intentionally omits `OFFSET` in favor of keyset pagination, `pgdorm` runs an equivalent 20-row keyset window `WHERE level = $1 AND journal_id > $2 ORDER BY journal_id LIMIT 20`).

---

## 2. How Model Width Affects Throughput (Simple vs. Wide)

Moving from a 4-column table (**Test 1**) to a 35-column table with `NUMERIC(12,8)` and `JSONB` (**Test 3**) stresses wire decoding and object hydration. Every ORM slows down on wider rows; Rust binary decoding + `__slots__` retains a wide lead on both ends.

![Simple 4-column vs Wide 35-column geometric mean rows/sec chart](../assets/art/diagrams/bench-orm-models.svg)

---

## 3. Breakdown by Operation Family

Instead of making you squint at 250+ raw numbers, the two charts below group the 11 upstream operations (**A–K**) into their four natural workload families (geometric mean across Tests 1, 2, and 3; **higher rows/s is better**):

### Writes (`A–C`) vs. Reads (`D–F`)

- **Writes:** **A** single row insert · **B** transactional batch insert (loop inside 1 tx) · **C** bulk insert.
- **Reads:** **D** filter large (~600 rows per level as ORM models) · **E** filter small (20-row page) · **F** random primary-key `get()`.

![Writes A-C vs Reads D-F geometric mean rows/sec chart](../assets/art/diagrams/bench-orm-writes-reads.svg)

### Raw Projections (`G–H`) vs. In-Transaction Mutations (`I–K`)

- **Projections:** **G** filter as Python `dict`s · **H** filter as raw `tuple`s (skipping full ORM model hydration).
- **Mutations:** **I** update whole row · **J** update single column (`level`) · **K** delete row — all run in transactions across ~3,000 rows split over 10 coroutines, where `pgdorm`'s 1-RTT `tx.pipeline(commit=True)` eliminates per-statement round trips.

![Projections G-H vs Mutations I-K geometric mean rows/sec chart](../assets/art/diagrams/bench-orm-proj-mut.svg)

---

## 4. Dive Deeper: Exact Per-Operation Numbers (A–K)

Want to inspect every individual operation (`A` through `K`) for a specific model? Expand any drawer below:

<!-- dorm:bench-orm raw-drawers -->
<details class="wire" markdown="1">
<summary>Test 1 · Simple model (4 columns) — raw rows/sec per operation (A–K)</summary>

| Op (rows/s, higher is better) | pgdorm | Tortoise | Piccolo | Django | Peewee | SA 2 | SQLModel |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | **7,726** | 5,640 | 5,555 | 1,852 | 2,195 | 3,214 | 2,413 |
| B · Insert batch (tx) | **104k** | 15.7k | 13.8k | 2,289 | 3,114 | 24.4k | 10.9k |
| C · Insert bulk | **137k** | 66.2k | 44.7k | 22.8k | 44.6k | 27.2k | 11.7k |
| D · Filter large | **1.25M** | 231k | 268k | 155k | 263k | 199k | 167k |
| E · Filter small (20) | **185k** | 46.6k | 41.4k | 17.0k | 27.5k | 45.0k | 43.9k |
| F · Get by PK | **10.8k** | 5,636 | 5,580 | 1,784 | 2,519 | 7,562 | 7,741 |
| G · Filter dicts | **951k** | 522k | 724k | 352k | 419k | 207k | 144k |
| H · Filter tuples | **1.33M** | 485k | 662k | 359k | 421k | 600k | 628k |
| I · Update whole | **109k** | 15.3k | 12.5k | 1,932 | 3,162 | 3,579 | 3,335 |
| J · Update partial | **102k** | 16.1k | 13.6k | 2,760 | 3,548 | 3,802 | 3,825 |
| K · Delete | **186k** | 17.0k | 15.8k | 2,779 | 3,848 | 3,759 | 3,846 |
| **Geometric Mean** | **147k** | 39.6k | 38.4k | 12.1k | 17.3k | 22.9k | 18.3k |

</details>

<details class="wire" markdown="1">
<summary>Test 2 · Relations model (self-FK + M2M) — raw rows/sec per operation (A–K)</summary>

| Op (rows/s, higher is better) | pgdorm | Tortoise | Piccolo | Django | Peewee | SA 2 | SQLModel |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | **7,248** | 4,241 | 4,909 | 1,943 | 2,335 | 2,829 | 2,430 |
| B · Insert batch (tx) | **102k** | 15.0k | 10.6k | 2,312 | 3,133 | 19.0k | 10.3k |
| C · Insert bulk | **123k** | 56.8k | 21.2k | 21.8k | 42.9k | 20.4k | 10.5k |
| D · Filter large | **1.19M** | 221k | 205k | 132k | 221k | 198k | 170k |
| E · Filter small (20) | **167k** | 46.8k | 36.3k | 15.4k | 24.6k | 46.1k | 46.3k |
| F · Get by PK | **10.8k** | 5,549 | 5,245 | 1,975 | 2,386 | 7,510 | 7,280 |
| G · Filter dicts | **908k** | 491k | 711k | 259k | 385k | 208k | 142k |
| H · Filter tuples | **1.38M** | 446k | 689k | 326k | 400k | 588k | 589k |
| I · Update whole | **79.1k** | 15.0k | 12.4k | 2,110 | 2,980 | 3,082 | 3,567 |
| J · Update partial | **85.1k** | 15.9k | 13.4k | 2,204 | 3,310 | 3,236 | 3,788 |
| K · Delete | **93.6k** | 10.7k | 11.6k | 631 | 3,479 | 1,193 | 3,483 |
| **Geometric Mean** | **128k** | 35.6k | 32.3k | 9,983 | 16.3k | 18.9k | 17.9k |

</details>

<details class="wire" markdown="1">
<summary>Test 3 · Wide model (35 columns + JSONB/Numeric) — raw rows/sec (A–K)</summary>

| Op (rows/s, higher is better) | pgdorm | Tortoise | Piccolo | Django | Peewee | SA 2 | SQLModel |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | **7,004** | 4,390 | 3,742 | 1,196 | 1,798 | 2,837 | 1,916 |
| B · Insert batch (tx) | **65.0k** | 9,092 | 6,014 | 1,308 | 2,463 | 11.8k | 4,866 |
| C · Insert bulk | **35.8k** | 14.1k | 8,006 | 9,134 | 11.1k | 13.8k | 5,298 |
| D · Filter large | **169k** | 49.9k | 42.4k | 49.6k | 41.2k | 71.6k | 60.4k |
| E · Filter small (20) | **83.6k** | 26.7k | 18.2k | 7,639 | 9,974 | 34.3k | 32.5k |
| F · Get by PK | **9,729** | 4,736 | 3,596 | 1,313 | 1,161 | 6,402 | 6,269 |
| G · Filter dicts | 130k | 95.7k | **190k** | 74.9k | 62.2k | 63.3k | 44.9k |
| H · Filter tuples | 177k | 85.5k | **184k** | 85.9k | 74.0k | 122k | 98.6k |
| I · Update whole | **95.9k** | 11.7k | 6,002 | 1,394 | 1,853 | 2,901 | 2,903 |
| J · Update partial | **89.1k** | 15.6k | 6,312 | 2,025 | 2,895 | 3,073 | 2,955 |
| K · Delete | **186k** | 16.7k | 15.2k | 2,501 | 3,651 | 3,062 | 3,082 |
| **Geometric Mean** | **64.6k** | 18.5k | 15.2k | 5,937 | 7,042 | 12.8k | 9,694 |

</details>
<!-- /dorm:bench-orm -->

---

## 5. Environment & How to Reproduce

<!-- dorm:bench-orm meta -->
- **Upstream suite:** [`tortoise/orm-benchmarks`](https://github.com/tortoise/orm-benchmarks) @ `6a5b4eb` (peer ORMs executed verbatim; `pgdorm` via `bench/orm_benchmarks/pgdorm_bench.py`)
- **Metric:** Throughput in **rows/sec** (**higher is better**), summarized via geometric mean across all 11 operations (A–K) × 3 model schemas
- **Parameters:** `ITERATIONS=1000` · `CONCURRENTS=10` (async ORMs run 10 concurrent coroutines; sync Django/Peewee run sequentially as configured upstream)
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7`
- **Libraries:** **pgdorm** `0.94.0` (pgdorm-wire (Rust)) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Peewee** `4.5.3` (psycopg3) · **SQLAlchemy 2 (async)** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg)
- **Snapshot:** `2026-12-06T13:39:36+00:00` · rev `yklpwunumtzt/93d9b30fa910`
<!-- /dorm:bench-orm -->

```bash
# Install benchmark peer ORMs and compile pgdorm in --release mode
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release

# Clones upstream tortoise/orm-benchmarks into a temp directory and runs all 7 contenders on PG 18
uv run --no-sync python -m bench.orm_benchmarks.run --iterations 1000 --concurrents 10
```

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Where pgdorm Does Not Win](trade-offs.md) | [Package & Wheel Footprint →](package-footprint.md) |
<!-- /dorm:nav -->
