# 14 · Multi-Tenant RLS Request (`rls_tenant_query`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 14 · Lisbon Can't See Porto](../story/14_multitenancy_rls.md)

Switch to a `NOBYPASSRLS` PostgreSQL role and tenant context (`app.tenant_id`), read all rows visible under PostgreSQL `FORCE ROW LEVEL SECURITY` (**no** `WHERE tenant_id = …` clause — the database policy enforces isolation), update one item's balance with `RETURNING`, and commit. `pgdorm` fuses `BEGIN`, both transaction-scoped `set_config(..., true)` calls (designed for PgBouncer transaction pooling; measured here on direct PostgreSQL), the `SELECT`, the `UPDATE … RETURNING`, and `COMMIT` into **<!-- dorm:benchval rls_tenant_query.pgdorm.rtts -->1<!-- /dorm:benchval --> single round trip**. Peers require **<!-- dorm:benchval rls_tenant_query.peers.rtts_range -->5–6<!-- /dorm:benchval --> RTTs** per request.

## Chart & metrics

![Multi-tenant RLS request wire RTTs chart](../assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **6.3M** (4.0M + 2.4M) | 0.11 ms | 335 B / 1.8 KiB | 1.77 ms |
| Iceaxe | **5** | **5.7M** (1.8M + 3.8M) | 0.10 ms | 239 B / 1.7 KiB | 2.93 ms |
| SQLDataclass | **5** | **7.6M** (3.8M + 3.8M) | 0.12 ms | 287 B / 1.7 KiB | 3.09 ms |
| SQLModel | **5** | **10.1M** (6.1M + 4.0M) | 0.11 ms | 287 B / 1.7 KiB | 3.72 ms |
| SQLAlchemy 2 | **5** | **10.2M** (6.0M + 4.2M) | 0.12 ms | 287 B / 1.7 KiB | 4.65 ms |
| Django ORM | **6** | **8.4M** (4.0M + 4.5M) | 0.11 ms | 858 B / 1.8 KiB | 3.67 ms |
| Oxyde | **6** | **10.4M** (2.8M + 7.5M) | 0.13 ms | 229 B / 1.8 KiB | 3.60 ms |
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
