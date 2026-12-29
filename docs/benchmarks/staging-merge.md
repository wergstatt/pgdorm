# 12 · Nightly Feed Merge (`staging_merge`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 13 · The Nightly Feed](../story/13_staging_and_merge_import.md)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, `MERGE … RETURNING merge_action(), sku, old.rate, new.rate`, and `COMMIT` into **1 single round trip**. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` also collapse the diff into **1 RTT** via a hand-assembled multi-branch writable CTE (`incoming`/`existing`/`upd`/`ins` + `UNION ALL`, `223.3M–225.6M` total instr vs `pgdorm`'s `248.0M`), while `Iceaxe` (`5` RTTs), `Oxyde` (`6` RTTs), and `Django ORM` (`6` RTTs) run transactional select → Python diff → update/insert loops.

## Chart & metrics

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **223.3M** (85.9M + 137.3M) | 1.16 MiB | 9.73 ms | 129.0 KiB / 107.4 KiB | 17.62 ms |
| SQLModel | **1** | **223.5M** (86.1M + 137.4M) | 1.17 MiB | 9.68 ms | 129.0 KiB / 107.4 KiB | 17.71 ms |
| SQLAlchemy 2 | **1** | **225.6M** (86.1M + 139.5M) | 1.17 MiB | 9.69 ms | 129.0 KiB / 107.4 KiB | 17.43 ms |
| **pgdorm** | **1** | **248.0M** (81.7M + 166.3M) | 916.7 KiB | 13.25 ms | 127.5 KiB / 107.7 KiB | 21.25 ms |
| Oxyde | **6** | **567.8M** (297.7M + 270.1M) | 3.07 MiB | 20.74 ms | 187.6 KiB / 91.8 KiB | 51.36 ms |
| Iceaxe | **5** | **846.0M** (613.7M + 232.4M) | 2.56 MiB | 16.88 ms | 255.9 KiB / 130.8 KiB | 71.88 ms |
| Django ORM | **6** | **2.92B** (2.61B + 315.8M) | 8.14 MiB | 22.91 ms | 378.1 KiB / 54.7 KiB | 231.5 ms |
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
