# 15 · Rich PostgreSQL Types Codec (`rich_types_codec`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 4 · A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md)

Write **1,000 structured audit envelopes** containing native PostgreSQL **`UUID`**, **`TEXT[]` arrays**, **`TIMESTAMPTZ`**, and **`JSONB`** columns, then read back and validate all matching envelopes (`source = 'desk' AND severity >= 3`) into **typed Pydantic `EnvelopePayload` models** (`isinstance(row.payload, EnvelopePayload)` asserted on every iteration across all 7 ORMs).

## Chart & metrics

![Rich PostgreSQL types codec benchmark chart](../assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **3** | **230.0M** (164.0M + 65.9M) | 877.3 KiB | 9.61 ms | 192.0 KiB / 41.5 KiB | 16.69 ms |
| Django ORM | **4** | **576.4M** (467.1M + 109.3M) | 2.87 MiB | 3.49 ms | 223.8 KiB / 56.9 KiB | 46.36 ms |
| Iceaxe | **4** | **592.8M** (484.1M + 108.6M) | 1.88 MiB | 4.80 ms | 243.6 KiB / 80.2 KiB | 44.92 ms |
| SQLDataclass | **6** | **235.0M** (136.5M + 98.5M) | 1.20 MiB | 4.67 ms | 244.6 KiB / 61.9 KiB | 21.51 ms |
| SQLAlchemy 2 | **6** | **253.1M** (154.0M + 99.1M) | 1.85 MiB | 4.24 ms | 244.6 KiB / 61.9 KiB | 22.97 ms |
| SQLModel | **6** | **254.8M** (156.2M + 98.5M) | 1.85 MiB | 4.19 ms | 244.6 KiB / 61.9 KiB | 22.83 ms |
| Oxyde | **6** | **369.9M** (280.3M + 89.6M) | 2.82 MiB | 4.07 ms | 185.0 KiB / 60.7 KiB | 30.10 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Binary `COPY` + zero-boilerplate typed `JSONB` hydration**
>
> In `pgdorm`, declaring `payload: Col[EnvelopePayload] = pgd.jsonb()` alongside `trace_id: Col[UUID]` and `tags: Col[list[str]]` requires zero custom `TypeDecorator`, custom `JSONField`, or post-query validation loop: `pool.copy_in()` streams native binary `UUID`, `TEXT[]`, `TIMESTAMPTZ`, and `JSONB` frames directly into PostgreSQL, and `pool.all()` decodes binary `JSONB` straight through `pydantic-core` into `EnvelopePayload` instances on lightweight `__slots__` rows.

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
