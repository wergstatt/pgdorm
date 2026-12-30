# 12 · Nightly Feed Merge (`staging_merge`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 13 · The Nightly Feed](../story/13_staging_and_merge_import.md)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, `MERGE … RETURNING merge_action(), sku, old.rate, new.rate`, and `COMMIT` into **1 single round trip**. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` also collapse the diff into **1 RTT** via a hand-assembled multi-branch writable CTE (`incoming`/`existing`/`upd`/`ins` + `UNION ALL`, `223.3M–225.6M` total instr vs `pgdorm`'s `248.0M`), while `Iceaxe` (`5` RTTs), `Oxyde` (`6` RTTs), and `Django ORM` (`6` RTTs) run transactional select → Python diff → update/insert loops.

## Chart & metrics

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 | **1** | **223.1M** (86.0M + 137.1M) | 1.17 MiB | 9.49 ms | 129.0 KiB / 107.4 KiB | 17.84 ms |
| SQLModel | **1** | **224.0M** (86.4M + 137.6M) | 1.17 MiB | 9.52 ms | 129.0 KiB / 107.4 KiB | 17.45 ms |
| SQLDataclass | **1** | **227.6M** (85.8M + 141.8M) | 1.16 MiB | 10.08 ms | 129.0 KiB / 107.4 KiB | 18.58 ms |
| **pgdorm** | **1** | **247.8M** (80.8M + 167.0M) | 917.1 KiB | 13.50 ms | 127.5 KiB / 107.7 KiB | 21.43 ms |
| Oxyde | **6** | **546.0M** (297.6M + 248.5M) | 3.07 MiB | 19.70 ms | 187.6 KiB / 91.8 KiB | 50.94 ms |
| Iceaxe | **5** | **849.6M** (616.5M + 233.1M) | 2.56 MiB | 16.54 ms | 255.9 KiB / 130.8 KiB | 72.69 ms |
| Django ORM | **6** | **2.90B** (2.60B + 306.6M) | 8.13 MiB | 21.33 ms | 378.1 KiB / 54.7 KiB | 226.0 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Native `MERGE … RETURNING OLD/NEW` + indexed `pg_temp` staging in 1 RTT**
>
> Computing before/after audit deltas in Python (`Iceaxe`, `Oxyde`, `Django ORM`) forces a full `SELECT` of existing rows, an in-memory dictionary diff, separate `UPDATE` and `INSERT` batches, and 5–6 round trips under a write lock (`567.8M–2.92B` total instr). Hand-assembled SQLAlchemy Core writable CTEs match `1` RTT for small single-statement batches, while `pgdorm` gives you native PostgreSQL `MERGE … RETURNING merge_action(), old.*, new.*` backed by an indexed, `ANALYZE`d `pg_temp` staging table in **1 RTT** with the **lowest Peak Python heap (`916.7 KiB`)** and scales cleanly to large feeds without manual CTE wiring.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code staging_merge -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 11 · Binary COPY](copy-ingest.md) | [13 · ON CONFLICT DO SELECT →](get-or-create-batch.md) |
<!-- /dorm:nav -->
