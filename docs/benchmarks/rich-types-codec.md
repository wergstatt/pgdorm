# 15 · Rich PostgreSQL Types Codec (`rich_types_codec`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 4 · A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md)

Write **1,000 structured audit envelopes** containing native PostgreSQL **`UUID`**, **`TEXT[]` arrays**, **`TIMESTAMPTZ`**, and **`JSONB`** columns, then read back and validate all matching envelopes (`source = 'desk' AND severity >= 3`) into **typed Pydantic `EnvelopePayload` models** (`isinstance(row.payload, EnvelopePayload)` asserted on every iteration across all 7 ORMs).

## Chart & metrics

![Rich PostgreSQL types codec benchmark chart](../assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **2** | **221.8M** (124.5M + 97.3M) | 1.20 MiB | 4.70 ms | 244.5 KiB / 61.8 KiB | 18.28 ms |
| SQLAlchemy 2 | **2** | **247.2M** (148.9M + 98.3M) | 1.86 MiB | 4.33 ms | 244.5 KiB / 61.8 KiB | 20.67 ms |
| SQLModel | **2** | **248.1M** (149.7M + 98.5M) | 1.86 MiB | 4.65 ms | 244.5 KiB / 61.8 KiB | 20.89 ms |
| Django ORM | **2** | **542.9M** (435.9M + 107.0M) | 3.13 MiB | 3.38 ms | 246.2 KiB / 56.9 KiB | 42.87 ms |
| **pgdorm** | **3** | **148.5M** (83.0M + 65.4M) | 453.6 KiB | 6.89 ms | 183.2 KiB / 41.5 KiB | 12.44 ms |
| Iceaxe | **4** | **586.5M** (479.4M + 107.1M) | 1.85 MiB | 5.25 ms | 243.6 KiB / 80.2 KiB | 45.40 ms |
| Oxyde | **6** | **386.2M** (290.7M + 95.5M) | 4.04 MiB | 3.47 ms | 185.0 KiB / 60.7 KiB | 31.18 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Binary `COPY` + zero-boilerplate typed `JSONB` hydration**
>
> In `pgdorm`, declaring `payload: Col[EnvelopePayload] = pgd.jsonb()` alongside `trace_id: Col[UUID]` and `tags: Col[list[str]]` requires zero custom `TypeDecorator`, custom `JSONField`, or post-query validation loop: `pool.copy_in()` streams native binary `UUID`, `TEXT[]`, `TIMESTAMPTZ`, and `JSONB` frames directly into PostgreSQL, and `pool.all()` decodes binary `JSONB` straight through `pydantic-core` into `EnvelopePayload` instances on lightweight `__slots__` rows. Note the RTT vs. CPU trade-off: `SQLDataclass`, `SQLAlchemy 2`, `SQLModel`, and `Django ORM` complete `AUTOCOMMIT` `INSERT` + `SELECT` in **2 RTTs** versus `pgdorm`'s **3 RTTs** (2-RTT `COPY` handshake + 1-RTT `SELECT`), yet `pgdorm`'s binary `COPY` + slotted decoding cuts **total CPU by 1.5×–3.9×** (`148.6M` vs `221.3M–587.6M`), **Peak Python heap by 2.7×–9.1×** (`453.8 KiB` vs `1.20–4.03 MiB`), and leads every peer on `0 ms` localhost (`12.25 ms` vs `18.60–44.40 ms`) and `1 ms/RTT` One-Zone — only crossing behind the 2-RTT `AUTOCOMMIT` `INSERT` peers once network ping reaches `10 ms/RTT`.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code rich_types_codec -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 14 · Multi-Tenant RLS](rls-tenant-query.md) | [16 · Job Queue Claim →](work-queue-claim.md) |
<!-- /dorm:nav -->
