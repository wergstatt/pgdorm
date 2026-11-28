# Standard 11-Op (A–K) × 3-Model ORM Benchmark

[← All benchmarks](index.md) · **Runner:** [`bench/orm_benchmarks/`](../../bench/orm_benchmarks/run.py)

> [!NOTE]
> **Clean-room third-party specification.** To answer *"what happens on a benchmark you didn't write?"*, we implemented the published 11-operation (**A–K**) × 3-model (**Simple**, **Relations**, **Wide 36-col**) specification from [`tortoise/orm-benchmarks`](https://github.com/tortoise/orm-benchmarks) cleanly from scratch (zero upstream code copied, as the upstream repository currently carries no open-source licence). Every contender runs in its own isolated Python 3.15 subprocess against the exact same PostgreSQL 18 schema and indexes, alongside a **raw `asyncpg` driver floor**.

## Overall Geometric Mean (33 workloads)

![Standard 11-op x 3-model ORM benchmark geometric mean chart](../assets/art/diagrams/bench-orm-benchmarks.svg)

<!-- dorm:bench-orm geomean -->
| Contender | Driver | Simple (4c) | Relations (FK+M2M) | Wide (36c) | Overall Geomean | % of `asyncpg` |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (prepared + pipe)** | `pgdorm-wire (Rust)` | 3,952 | 3,817 | 2,372 | **3,295 ops/s** | 111% |
| asyncpg (raw floor) | `asyncpg` | 3,587 | 3,443 | 2,134 | **2,976 ops/s** | 100% |
| **pgdorm (ad-hoc)** | `pgdorm-wire (Rust)` | 2,991 | 2,848 | 1,971 | **2,560 ops/s** | 86% |
| Peewee | `psycopg3` | 2,537 | 2,436 | 1,132 | **1,913 ops/s** | 64% |
| Django ORM | `psycopg3` | 2,155 | 2,066 | 1,149 | **1,723 ops/s** | 58% |
| Tortoise ORM | `asyncpg` | 1,587 | 1,558 | 1,090 | **1,392 ops/s** | 47% |
| Piccolo ORM | `asyncpg` | 1,335 | 1,369 | 844.8 | **1,156 ops/s** | 39% |
| SQLAlchemy 2 | `asyncpg` | 1,306 | 1,328 | 767.6 | **1,100 ops/s** | 37% |
| SQLModel | `asyncpg` | 958.8 | 1,318 | 709.2 | **964.0 ops/s** | 32% |
<!-- /dorm:bench-orm -->

> [!IMPORTANT]
> **Honest read of the numbers:**
>
> - **Where `pgdorm` shines:** multi-row reads (**D** filter large, **G** dicts, **H** tuples), bulk inserts (**C** via `UNNEST` — **111k rows/s** Simple / **30.1k rows/s** Wide), wide 36-column binary decoding (**Wide** model geomean **2,372 ops/s** vs best peer 1,149 ops/s), and batched transactions when pipelined (**B** with `tx.pipeline(commit=True)` — **33.1k rows/s**).
> - **Where `pgdorm` trails on 0 ms localhost:** single-row operations still trail the raw `asyncpg` driver floor (**F** get by PK: 3,126 vs `asyncpg` 3,974 ops/s; **A/I/J/K** single-row writes) because each await crosses the PyO3 `future_into_py` ↔ Tokio boundary. On Simple and Relations single-row updates/deletes (**I**, **J**, **K**), Peewee's thin synchronous `psycopg3` path also edges out `pgdorm` on 0 ms localhost.
> - **Schema hygiene note:** the standard `Journal(id, timestamp, level, text)` model uses a bare `id` primary key instead of `ob_journal_id`, so `pgdorm` binds it with `strict_pk=False` — the exact same opt-out used by `pgdorm scaffold --mode bind`.

---

## Model 1 · Simple (`ob_journal`, 4 columns)

`id` (`INT4` identity PK), `timestamp` (`TIMESTAMPTZ`), `level` (`INT2`, indexed), `text` (`VARCHAR(255)`, indexed). Bold marks the highest-throughput ORM per row (raw `asyncpg` is the non-ORM control floor in the final column).

<!-- dorm:bench-orm simple -->
| Op (ops/s, higher is better) | pgdorm | pgdorm (prep) | SA 2 | SQLModel | Django | Tortoise | Piccolo | Peewee | asyncpg |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | 2,151 | **2,318** | 826.3 | 519.2 | 1,644 | 1,233 | 1,285 | 2,192 | 2,522 |
| B · Insert batch (tx) | 3,073 | **33.1k** | 14.3k | 7,566 | 2,482 | 3,127 | 2,798 | 3,172 | 4,404 |
| C · Insert bulk | 103k | **111k** | 53.2k | 48.3k | 53.6k | 49.2k | 39.3k | 53.3k | 89.8k |
| D · Filter large (200) | **1,767** | 1,749 | 498.0 | 344.9 | 925.0 | 558.6 | 598.5 | 910.1 | 1,819 |
| E · Filter small (20) | 1,922 | **2,318** | 619.2 | 400.8 | 1,514 | 1,063 | 752.8 | 1,994 | 2,849 |
| F · Get by PK | **3,126** | 2,992 | 942.2 | 635.8 | 2,210 | 1,415 | 973.1 | 2,366 | 3,974 |
| G · Filter dicts (200) | 1,530 | **1,691** | 488.9 | 349.9 | 1,339 | 926.2 | 716.8 | 1,235 | 1,863 |
| H · Filter tuples (200) | 1,768 | **1,861** | 525.4 | 357.5 | 1,377 | 730.5 | 659.7 | 1,289 | 1,975 |
| I · Update whole | 2,023 | 2,134 | 677.4 | 611.4 | 1,905 | 1,042 | 912.7 | **2,196** | 2,476 |
| J · Update partial | 1,990 | 2,086 | 719.5 | 622.9 | 1,855 | 1,178 | 923.9 | **2,407** | 2,455 |
| K · Delete | 2,174 | **2,546** | 826.6 | 791.9 | 1,056 | 1,218 | 973.1 | 2,094 | 2,750 |
| **Geometric Mean** | 2,991 | **3,952** | 1,306 | 958.8 | 2,155 | 1,587 | 1,335 | 2,537 | 3,587 |
<!-- /dorm:bench-orm -->

---

## Model 2 · Relations (`ob_rel_node` + self-FK + M2M tags)

Base 4 columns plus self-referential `parent_id` FK (`ON DELETE SET NULL`), tag lookup table, and M2M link table.

<!-- dorm:bench-orm relations -->
| Op (ops/s, higher is better) | pgdorm | pgdorm (prep) | SA 2 | SQLModel | Django | Tortoise | Piccolo | Peewee | asyncpg |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | 2,000 | 2,147 | 807.8 | 829.5 | 2,001 | 1,337 | 935.5 | **2,233** | 2,541 |
| B · Insert batch (tx) | 2,986 | **29.8k** | 14.0k | 12.6k | 2,639 | 3,002 | 2,153 | 3,118 | 3,974 |
| C · Insert bulk | 94.5k | **101k** | 58.7k | 57.1k | 47.9k | 45.1k | 21.1k | 44.0k | 73.6k |
| D · Filter large (200) | 1,564 | **1,776** | 476.5 | 457.9 | 779.6 | 548.3 | 407.8 | 807.9 | 2,006 |
| E · Filter small (20) | 2,035 | **2,448** | 673.6 | 658.8 | 1,463 | 1,028 | 766.9 | 1,857 | 3,166 |
| F · Get by PK | **2,991** | 2,927 | 856.5 | 939.2 | 2,099 | 1,414 | 1,345 | 2,458 | 3,464 |
| G · Filter dicts (200) | 1,384 | **1,551** | 545.7 | 509.6 | 1,159 | 765.4 | 968.4 | 1,166 | 1,657 |
| H · Filter tuples (200) | 1,644 | **1,800** | 599.8 | 603.5 | 1,309 | 672.8 | 908.1 | 1,179 | 1,745 |
| I · Update whole | 2,018 | 2,390 | 661.5 | 697.5 | 1,578 | 1,229 | 1,519 | **2,410** | 2,327 |
| J · Update partial | 2,034 | **2,172** | 741.3 | 692.5 | 1,927 | 1,190 | 1,124 | 2,134 | 2,773 |
| K · Delete | 1,992 | 2,102 | 775.2 | 826.3 | 1,049 | 1,210 | 1,181 | **2,238** | 2,642 |
| **Geometric Mean** | 2,848 | **3,817** | 1,328 | 1,318 | 2,066 | 1,558 | 1,369 | 2,436 | 3,443 |
<!-- /dorm:bench-orm -->

---

## Model 3 · Wide (`ob_wide`, 36 typed columns)

Base 4 columns plus **32 extra typed columns** (4 each of `INT4`, `INT8`, `FLOAT8`, `VARCHAR(64)`, `BOOL`, `NUMERIC(12,2)`, `DATE`, `TIMESTAMPTZ` — split half `NOT NULL`, half nullable). Wide rows amplify binary wire decoding and Python hydration overhead.

<!-- dorm:bench-orm wide -->
| Op (ops/s, higher is better) | pgdorm | pgdorm (prep) | SA 2 | SQLModel | Django | Tortoise | Piccolo | Peewee | asyncpg |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Insert single | **1,899** | 1,837 | 700.9 | 739.4 | 1,313 | 1,170 | 1,046 | 1,585 | 2,386 |
| B · Insert batch (tx) | 2,397 | **10.5k** | 6,590 | 3,318 | 1,629 | 2,581 | 1,981 | 1,962 | 3,152 |
| C · Insert bulk | 29.5k | **30.1k** | 2,596 | 2,558 | 12.0k | 16.6k | 5,624 | 6,878 | 7,116 |
| D · Filter large (200) | 701.0 | **762.0** | 317.0 | 306.4 | 396.4 | 238.9 | 167.3 | 259.8 | 916.9 |
| E · Filter small (20) | 1,727 | **1,800** | 643.7 | 621.3 | 784.2 | 741.0 | 524.6 | 1,048 | 2,121 |
| F · Get by PK | 2,501 | **2,614** | 905.4 | 821.6 | 1,652 | 1,252 | 1,117 | 1,670 | 3,590 |
| G · Filter dicts (200) | 671.1 | **704.9** | 316.9 | 320.1 | 382.4 | 425.0 | 319.2 | 285.5 | 733.0 |
| H · Filter tuples (200) | 861.6 | **925.4** | 387.9 | 389.1 | 397.3 | 372.6 | 277.8 | 272.0 | 909.1 |
| I · Update whole | 1,744 | **1,788** | 341.3 | 399.3 | 1,164 | 896.5 | 860.3 | 1,197 | 2,425 |
| J · Update partial | 2,017 | **2,243** | 687.1 | 574.3 | 1,694 | 1,303 | 1,316 | 1,800 | 2,763 |
| K · Delete | 2,109 | **2,446** | 853.4 | 814.1 | 1,163 | 1,252 | 1,364 | 2,410 | 2,502 |
| **Geometric Mean** | 1,971 | **2,372** | 767.6 | 709.2 | 1,149 | 1,090 | 844.8 | 1,132 | 2,134 |
<!-- /dorm:bench-orm -->

---

## Environment & Reproduction

<!-- dorm:bench-orm meta -->
- **Spec:** clean-room A-K x 3-model (inspired by tortoise/orm-benchmarks, zero copied code)
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7`
- **Dataset:** 2,000 seeded rows/model · batch=50 · bulk=500 · isolated subprocess per contender
- **Contenders:** **pgdorm (ad-hoc)** `0.1.0` (pgdorm-wire (Rust)) · **pgdorm (prepared + pipe)** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3) · **asyncpg (raw floor)** `0.32.0` (asyncpg)
- **Snapshot:** `2026-11-28T20:01:43+00:00` · rev `pnwpzomktkkm/febc7b770867`
<!-- /dorm:bench-orm -->

```bash
# Compile pgdorm in release mode and run all 9 contenders on a fresh PostgreSQL 18 container
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release
uv run --no-sync python -m bench.orm_benchmarks.run
```

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Benchmarks](index.md) | [1 · Multi-Stmt Tx →](pipeline-tx.md) |
<!-- /dorm:nav -->
