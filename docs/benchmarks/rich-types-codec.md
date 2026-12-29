# 15 · Rich PostgreSQL Types Codec (`rich_types_codec`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 4 · A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md)

Write **1,000 structured audit envelopes** containing native PostgreSQL **`UUID`**, **`TEXT[]` arrays**, **`TIMESTAMPTZ`**, and **`JSONB`** columns, then read back and validate all matching envelopes (`source = 'desk' AND severity >= 3`) into **typed Pydantic `EnvelopePayload` models** (`isinstance(row.payload, EnvelopePayload)` asserted on every iteration across all 7 ORMs).

## Chart & metrics

![Rich PostgreSQL types codec benchmark chart](../assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **2** | **249.2M** (149.5M + 99.8M) | 1.86 MiB | 5.86 ms | 244.5 KiB / 61.8 KiB | 22.78 ms |
| SQLDataclass | **2** | **397.6M** (124.0M + 273.6M) | 1.20 MiB | 4.42 ms | 244.5 KiB / 61.8 KiB | 18.67 ms |
| SQLAlchemy 2 | **2** | **443.8M** (148.7M + 295.1M) | 1.86 MiB | 4.70 ms | 244.5 KiB / 61.8 KiB | 22.11 ms |
| Django ORM | **2** | **545.7M** (438.8M + 106.9M) | 3.13 MiB | 3.70 ms | 246.2 KiB / 56.9 KiB | 44.42 ms |
| **pgdorm** | **3** | **144.5M** (78.9M + 65.5M) | 453.7 KiB | 6.76 ms | 183.2 KiB / 41.5 KiB | 12.23 ms |
| Iceaxe | **4** | **1.32B** (479.2M + 843.9M) | 1.85 MiB | 5.22 ms | 243.6 KiB / 80.2 KiB | 43.41 ms |
| Oxyde | **6** | **617.5M** (291.8M + 325.7M) | 4.04 MiB | 3.90 ms | 185.0 KiB / 60.7 KiB | 34.10 ms |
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
| [← 14 · Multi-Tenant RLS](rls-tenant-query.md) | [19 · Streaming Export →](stream-export.md) |
<!-- /dorm:nav -->
