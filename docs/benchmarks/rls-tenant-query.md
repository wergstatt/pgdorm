# 14 · Multi-Tenant RLS Request (`rls_tenant_query`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 14 · Lisbon Can't See Porto](../story/14_multitenancy_rls.md)

Switch to a `NOBYPASSRLS` PostgreSQL role and tenant context (`app.tenant_id`), read all rows visible under PostgreSQL `FORCE ROW LEVEL SECURITY` (**no** `WHERE tenant_id = …` clause — the database policy enforces isolation), update one item's balance with `RETURNING`, and commit. `pgdorm` fuses `BEGIN`, both transaction-scoped `set_config(..., true)` calls (designed for PgBouncer transaction pooling; measured here on direct PostgreSQL), the `SELECT`, the `UPDATE … RETURNING`, and `COMMIT` into **<!-- dorm:benchval rls_tenant_query.pgdorm.rtts -->1<!-- /dorm:benchval --> single round trip**. Peers require **<!-- dorm:benchval rls_tenant_query.peers.rtts_range -->5–6<!-- /dorm:benchval --> RTTs** per request.

## Chart & metrics

![Multi-tenant RLS request wire RTTs chart](../assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **4.5M** (2.3M + 2.1M) | 0.13 ms | 335 B / 1.8 KiB | 1.56 ms |
| SQLModel | **5** | **10.4M** (6.1M + 4.3M) | 0.12 ms | 287 B / 1.7 KiB | 5.04 ms |
| Iceaxe | **5** | **28.0M** (1.9M + 26.1M) | 0.10 ms | 239 B / 1.7 KiB | 3.24 ms |
| SQLAlchemy 2 | **5** | **37.5M** (6.0M + 31.5M) | 0.11 ms | 287 B / 1.7 KiB | 4.36 ms |
| SQLDataclass | **5** | **38.6M** (3.9M + 34.7M) | 0.11 ms | 287 B / 1.7 KiB | 3.91 ms |
| Django ORM | **6** | **9.1M** (4.0M + 5.1M) | 0.12 ms | 858 B / 1.8 KiB | 3.94 ms |
| Oxyde | **6** | **28.8M** (3.0M + 25.8M) | 0.12 ms | 229 B / 1.8 KiB | 4.18 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Tenant isolation with zero extra round trips**
>
> Many teams avoid PostgreSQL Row-Level Security because issuing `BEGIN`, `SET LOCAL ROLE`, `SET LOCAL app.tenant_id`, the actual queries, and `COMMIT` sequentially multiplies request latency. `pool.transaction(pgd.TxOptions(local_settings=...))` + `tx.pipeline(commit=True)` pipelines every `set_config(..., true)` alongside your statements and `COMMIT` in one network turnaround.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code rls_tenant_query -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 13 · ON CONFLICT DO SELECT](get-or-create-batch.md) | [15 · Rich Types Codec →](rich-types-codec.md) |
<!-- /dorm:nav -->
