# 12 · Nightly Feed Merge (`staging_merge`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 13 · The Nightly Feed](../story/13_staging_and_merge_import.md)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, `MERGE … RETURNING merge_action(), sku, old.rate, new.rate`, and `COMMIT` into **1 single round trip**. Peer ORMs run their idiomatic transactional select → diff → bulk update/upsert/insert workflow.

## Chart & metrics

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **260.0M** (92.6M + 167.4M) | 917.5 KiB | 13.72 ms | 105.7 KiB / 107.7 KiB | 22.62 ms |
| SQLDataclass | **5** | **461.1M** (234.4M + 226.7M) | 1.66 MiB | 16.31 ms | 259.7 KiB / 112.3 KiB | 46.74 ms |
| SQLAlchemy 2 | **5** | **534.2M** (304.7M + 229.5M) | 3.94 MiB | 15.75 ms | 259.7 KiB / 112.3 KiB | 52.01 ms |
| SQLModel | **5** | **545.5M** (316.9M + 228.5M) | 4.15 MiB | 15.55 ms | 259.7 KiB / 112.3 KiB | 52.13 ms |
| Oxyde | **6** | **546.1M** (297.5M + 248.6M) | 3.07 MiB | 19.68 ms | 187.6 KiB / 91.8 KiB | 50.91 ms |
| Iceaxe | **5** | **846.8M** (614.4M + 232.5M) | 2.56 MiB | 16.37 ms | 255.9 KiB / 130.8 KiB | 72.35 ms |
| Django ORM | **6** | **2.88B** (2.60B + 278.5M) | 7.91 MiB | 22.69 ms | 262.0 KiB / 82.0 KiB | 226.9 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why `MERGE … RETURNING OLD/NEW` beats client-side diffing**
>
> Computing before/after audit deltas in Python forces a full `SELECT` of existing rows, an in-memory dictionary diff, separate `UPDATE` and `INSERT` batches, and 5–7 round trips under a write lock. Pushing the entire staged merge into one PostgreSQL pipeline keeps the lock window minimal and returns exact `OLD` / `NEW` values directly from the database.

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
