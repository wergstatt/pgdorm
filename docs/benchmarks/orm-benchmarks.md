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

We show **two** `pgdorm` bars so the comparison stays completely transparent:

- **`pgdorm` (standard):** Matches the exact sequential-loop-inside-a-transaction structure used by upstream peers in Ops **B**, **I**, **J**, and **K** (one `await` per statement, ad-hoc query construction).
- **`pgdorm (prep+pipe)`:** Uses `pgdorm`'s idiomatic compile-once `pg.prepare()` and `tx.pipeline(commit=True)` so statements inside a transaction flush in **1 wire round trip** instead of 100–300 sequential round trips.

> [!IMPORTANT]
> **Honest read — where `pgdorm` wins and where peers still beat it:**
>
> - **Where `pgdorm` leads:** Under 10 concurrent coroutines, Tokio multiplexes PostgreSQL I/O cleanly while Rust decodes binary tuples straight into `__slots__` — pushing `pgdorm` ahead of every peer on **filtered reads (D, E)**, **bulk `UNNEST` inserts (C)**, **random PK lookups (F)**, and **overall geometric mean** even *without* pipelining.
> - **Where sequential `pgdorm` trails peers:** When running a naive Python `for` loop that awaits one statement at a time inside a transaction (**B** batch insert, **I/J** single-row updates, **K** deletes), **Tortoise ORM** and **Piccolo ORM** beat unpipelined `pgdorm` (e.g. ~15k–17k vs ~9.5k–10.7k rows/s in Test 1) because each individual `await` crosses the PyO3 ↔ Tokio boundary. Switching that exact loop to `tx.pipeline(commit=True)` flips it into a **10×–18× lead** (~119k–195k rows/s).
> - **Where Piccolo leads on wide dicts:** In **Test 3 (Wide) Op G (Filter dicts)**, Piccolo ORM (`189.5k rows/s`) beats `pgdorm` (`122.1k rows/s`) because `asyncpg` materializes dict-like rows directly without a Python `dict(zip(...))` pass.
> - **Two deliberate API notes:** Upstream's `Journal` model uses a bare `id` PK (`pgdorm` binds it with `strict_pk=False`), and upstream's Op **E** uses `LIMIT 20 OFFSET <random>` (since `pgdorm` intentionally omits `OFFSET` in favor of keyset pagination, `pgdorm` runs an equivalent 20-row keyset window `WHERE level = $1 AND id > $2 ORDER BY id LIMIT 20`).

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
- **Mutations:** **I** update whole row · **J** update single column (`level`) · **K** delete row — all run in transactions across ~3,000 rows split over 10 coroutines. Notice the sharp contrast between sequential awaits (`pgdorm`) and 1-RTT pipelining (`pgdorm prep+pipe`).

![Projections G-H vs Mutations I-K geometric mean rows/sec chart](../assets/art/diagrams/bench-orm-proj-mut.svg)

---

## 4. Dive Deeper: Exact Per-Operation Numbers (A–K)

Want to inspect every individual operation (`A` through `K`) for a specific model? Expand any drawer below:

<!-- dorm:bench-orm raw-drawers -->
<details class="wire" markdown="1">
<summary>Test 1 · Simple model (4 columns) — raw rows/sec per operation (A–K)</summary>

| Op (rows/s, higher is better) | pgdorm | pgdorm (pipe) | Tortoise | Piccolo | Django | Peewee | SA 2 | SQLModel |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | **6,020** | 5,801 | 4,842 | 4,721 | 1,687 | 2,071 | 2,895 | 2,102 |
| B · Insert batch (tx) | 8,639 | **112k** | 6,589 | 11.8k | 2,448 | 2,894 | 23.4k | 10.3k |
| C · Insert bulk | 113k | **139k** | 62.8k | 40.2k | 23.5k | 43.0k | 25.2k | 10.2k |
| D · Filter large | 1.16M | **1.27M** | 221k | 259k | 147k | 243k | 181k | 155k |
| E · Filter small (20) | 106k | **168k** | 48.1k | 36.1k | 18.3k | 24.6k | 44.1k | 41.7k |
| F · Get by PK | **10.3k** | 9,570 | 5,312 | 5,343 | 2,106 | 2,527 | 6,944 | 6,992 |
| G · Filter dicts | 818k | **914k** | 533k | 729k | 309k | 440k | 201k | 135k |
| H · Filter tuples | 1.27M | **1.37M** | 492k | 684k | 309k | 445k | 570k | 361k |
| I · Update whole | 7,331 | **108k** | 14.4k | 13.1k | 2,146 | 2,923 | 3,192 | 2,111 |
| J · Update partial | 7,275 | **104k** | 14.2k | 12.6k | 2,284 | 3,223 | 3,466 | 2,730 |
| K · Delete | 8,589 | **176k** | 14.7k | 14.6k | 2,581 | 3,447 | 3,504 | 3,265 |
| **Geometric Mean** | 48.6k | **141k** | 34.7k | 36.1k | 11.9k | 16.5k | 21.3k | 15.1k |

</details>

<details class="wire" markdown="1">
<summary>Test 2 · Relations model (self-FK + M2M) — raw rows/sec per operation (A–K)</summary>

| Op (rows/s, higher is better) | pgdorm | pgdorm (pipe) | Tortoise | Piccolo | Django | Peewee | SA 2 | SQLModel |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | 6,078 | **6,826** | 4,620 | 4,129 | 1,822 | 2,148 | 2,561 | 1,685 |
| B · Insert batch (tx) | 7,930 | **86.5k** | 11.8k | 10.1k | 2,418 | 3,312 | 19.7k | 9,350 |
| C · Insert bulk | **129k** | 110k | 53.4k | 20.2k | 22.0k | 39.8k | 20.0k | 10.6k |
| D · Filter large | 1.16M | **1.24M** | 212k | 195k | 150k | 215k | 191k | 154k |
| E · Filter small (20) | 95.7k | **171k** | 44.7k | 32.8k | 18.3k | 25.7k | 45.7k | 40.7k |
| F · Get by PK | 10.2k | **10.5k** | 5,486 | 4,904 | 2,094 | 2,597 | 6,546 | 5,953 |
| G · Filter dicts | 782k | **857k** | 515k | 656k | 276k | 339k | 189k | 115k |
| H · Filter tuples | 1.22M | **1.41M** | 469k | 631k | 334k | 351k | 552k | 388k |
| I · Update whole | 7,300 | **75.6k** | 13.6k | 11.7k | 1,927 | 3,045 | 2,657 | 1,918 |
| J · Update partial | 7,169 | **68.0k** | 13.9k | 11.6k | 2,085 | 3,134 | 2,947 | 2,448 |
| K · Delete | 8,332 | **75.0k** | 10.2k | 10.2k | 622 | 3,144 | 1,059 | 2,440 |
| **Geometric Mean** | 47.7k | **119k** | 34.0k | 29.6k | 10.2k | 15.7k | 17.6k | 13.7k |

</details>

<details class="wire" markdown="1">
<summary>Test 3 · Wide model (35 columns + JSONB/Numeric) — raw rows/sec (A–K)</summary>

| Op (rows/s, higher is better) | pgdorm | pgdorm (pipe) | Tortoise | Piccolo | Django | Peewee | SA 2 | SQLModel |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | 4,510 | **6,536** | 3,667 | 3,506 | 1,019 | 1,585 | 2,548 | 1,603 |
| B · Insert batch (tx) | 5,401 | **64.1k** | 8,228 | 5,857 | 1,394 | 2,323 | 11.0k | 3,066 |
| C · Insert bulk | 33.2k | **34.8k** | 14.2k | 7,846 | 9,405 | 11.0k | 12.0k | 4,788 |
| D · Filter large | 150k | **160k** | 53.7k | 41.2k | 47.4k | 40.1k | 66.5k | 51.1k |
| E · Filter small (20) | 58.5k | **76.5k** | 27.4k | 15.5k | 9,868 | 10.6k | 33.2k | 30.2k |
| F · Get by PK | 7,251 | **9,122** | 4,169 | 3,313 | 1,359 | 1,269 | 6,166 | 6,011 |
| G · Filter dicts | 101k | 120k | 109k | **185k** | 69.7k | 60.5k | 61.6k | 43.1k |
| H · Filter tuples | 101k | 166k | 94.9k | **178k** | 87.2k | 68.1k | 117k | 92.5k |
| I · Update whole | 6,476 | **92.3k** | 11.9k | 5,640 | 1,367 | 1,784 | 2,630 | 2,488 |
| J · Update partial | 6,853 | **88.5k** | 14.9k | 5,866 | 2,004 | 2,855 | 2,754 | 2,646 |
| K · Delete | 7,772 | **162k** | 15.5k | 14.6k | 2,429 | 3,493 | 2,825 | 2,745 |
| **Geometric Mean** | 19.8k | **60.9k** | 18.3k | 14.4k | 5,970 | 6,868 | 11.9k | 8,452 |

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
- **Libraries:** **pgdorm** `0.13.0` (pgdorm-wire (Rust)) · **pgdorm (prepared + pipe)** `0.13.0` (pgdorm-wire (Rust)) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Peewee** `4.5.3` (psycopg3) · **SQLAlchemy 2 (async)** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg)
- **Snapshot:** `2026-12-03T18:49:10+00:00` · rev `oylzzpwwvqly/eb93b2fe0b85`
<!-- /dorm:bench-orm -->

```bash
# Install benchmark peer ORMs and compile pgdorm in --release mode
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release

# Clones upstream tortoise/orm-benchmarks into a temp directory and runs all 8 contenders on PG 18
uv run --no-sync python -m bench.orm_benchmarks.run --iterations 1000 --concurrents 10
```

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Where pgdorm Does Not Win](trade-offs.md) | [Package & Wheel Footprint →](package-footprint.md) |
<!-- /dorm:nav -->
