# When NOT to Use `pgdorm` & Known Limitations

`pgdorm` is deliberately opinionated. Its guarantees — 1-RTT pipelining, constant SQL shapes, compile-time join linting, and structural SQL AST branch coverage proven inside PostgreSQL — come directly from saying **no** to patterns that break static analysis or protocol hygiene.

If your project falls into one of the categories below, stop here and choose a tool built for that job rather than fighting `pgdorm`'s guardrails.

---

## 1. Untyped document-centric `JSONB` schemas

**`pgdorm` forbids untyped `dict` / `JsonObject` `JSONB` columns at class-definition time (`SchemaLintError`).**

- `pgdorm` **does** support **typed, Pydantic-validated `pg.jsonb()` columns** (`BaseModel`, `@dataclass`, and discriminated `Union` models for zero-downtime schema evolution, with `.json_get()`, `.json_text()`, `.json_contains()`, `.json_has_key()`, and `GIN` indexes — see [Extensions, Typed JSONB & Temporal Constraints](extensions-and-jsonb.md)).
- What `pgdorm` refuses is **schemaless document bags** (`Col[dict[str, object]]` or `Col[JsonObject]`). If your domain genuinely revolves around arbitrary user-defined document blobs with unpredictable keys or heavy `jsonb_path_query` scripting, use a driver or ORM designed for schemaless document storage in PostgreSQL.
- **When `pgdorm` still fits:** structured relational schemas with either normalized columns, `TypeTable` lookups, or strongly typed versioned `pg.jsonb()` payloads.

---

## 2. Legacy or brownfield schemas with non-conformant primary keys

`pgdorm` is designed **greenfield-first**. Its schema linter enforces strict relational conventions at import time:

- Permanent tables must declare an own `<table_name>_id` integer primary key (exemptions: `temp=pg.enums.OnCommit.*`, `read_only=True`, and partitioned tables adding `pg.partition_key(...)`). For multi-table subtype hierarchies, use own-PK 1:1 extension tables linked by composite foreign keys (see [Composite-FK 1:1 Subtype Composition](../cookbook/composite-fk-subtypes.md)).
- External/API-facing UUID identifiers use `pg.public_id()` alongside the internal integer primary key rather than replacing it with an arbitrary UUID primary key.
- Multi-column composite primary keys (outside partitioned tables), string enum discriminators, and implicit `public` schema tables are rejected.

If you are inheriting a large legacy database with UUID primary keys, composite keys everywhere, or naming conventions you cannot change, do not force `pgdorm` over the whole database. Instead, either stay with a flexible multi-convention ORM (see [Coming From Another ORM?](coming-from-other-orms.md)) or isolate new greenfield services in their own `schema="..."` namespace alongside legacy tables (see [Adopting Existing Databases](../assimilation/index.md)).

---

## 3. Raw SQL escape hatches & unmanaged server routines

**`pgdorm` has zero public raw SQL execution APIs** — `execute_raw`, `query_raw`, and `pg.raw` do not exist. Every query is built from typed Python AST primitives so the compiler can enforce join lints, SQL shape stability, and branch-coverage probing.

- **Extensions are first-class:** `pgdorm` ships the **Extension Author Toolkit** (`pg.Extension`, `pg.IndexAccessMethod`, `pg.InfixOp`, `Expr.op()`, `pg.CustomType` with comma typmods, `pg.Index(using=..., with_=...)`, `pg.select_from_func()`, `pg.Exclude`, and `pg.ExternalPartition`) so indexed extension queries (`pgvector` `<->` / `<=>`, PostGIS `&&`, `pg_trgm` `%`) run natively through PostgreSQL GiST, GIN, IVFFlat, and HNSW indexes. See [Extensions, Typed JSONB & Temporal Constraints](extensions-and-jsonb.md).
- **Where a sidecar pool is still needed:** if your workload depends heavily on `FDW` foreign tables, legacy `INHERITS` hierarchies, or `CALL` stored procedures — or you prefer writing arbitrary hand-tuned SQL strings directly — keep your core relational domain in `pgdorm` and open a small sidecar `psycopg` pool for those routines. See [Production Apps: Query Boundaries](production-apps.md#5-query-boundaries-what-pgdorm-can-cannot-express).

---

## 4. Apps expecting an Identity Map or stateful `Session`

`pgdorm` models are stateless, `__slots__`-backed Python objects (`zero __dict__`). There is **no** session-scoped Identity Map, **no** lazy attribute loading on attribute access, and **no** implicit Unit-of-Work dirty tracking.

- If your architecture relies on calling `get_by_pk()` across multiple decoupled service layers inside one transaction and expecting the ORM to deduplicate those reads in RAM, a session-based ORM with an Identity Map will beat `pgdorm` in both CPU and RTTs — measured openly in [Workload 11 · Repeated-PK Service Lookups](../benchmarks/identity-map-read.md) and [Where `pgdorm` Does Not Win](../benchmarks/trade-offs.md).
- **Idiomatic `pgdorm` pattern:** fetch required entities explicitly at the request boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects down to pure domain functions.

---

## 5. Synchronous-only runtimes & multi-database portability

- **Async-only runtime:** `pgdorm`'s `Pool`, `ReadPool`, `Transaction`, and `Listener` run on an embedded Rust Tokio runtime and expose `async`/`await` APIs only. If you have a synchronous WSGI application or scripts that cannot run an `asyncio` event loop, use a synchronous PostgreSQL driver.
- **Modern PostgreSQL only:** `pgdorm` requires a modern PostgreSQL server and runtime (see [Requirements](first-shift.md#requirements)) and will never add SQLite, MySQL, or older PostgreSQL compatibility shims. If you need multi-database portability or local SQLite test runs, `pgdorm` is the wrong tool.

---

## 6. Custom Rust wire client authentication scope

`pgdorm` speaks the PostgreSQL v3 binary wire protocol directly in Rust (`pgdorm-wire`) rather than wrapping `libpq`.

- **Supported today:** `SCRAM-SHA-256`, `SCRAM-SHA-256-PLUS` (TLS channel binding), `MD5`, cleartext, and `trust` authentication; TLS via `rustls` (`sslmode=disable|prefer|require|verify-ca|verify-full`, client certificates); and PgBouncer transaction pooling (`PoolMode.TRANSACTION`).
- **Not yet supported:** Kerberos / `GSSAPI`, `SSPI`, `OAuth` bearer tokens, `~/.pgpass` / `pg_service.conf` files, and multi-host failover DSN lists (`host1,host2`). If your enterprise environment mandates Kerberos/GSSAPI or `libpq`-specific auth plugins, use a `libpq`-backed driver until support lands.

---

## 7. Known roadmap limitations

- **Multi-dimensional arrays (`int[][]`):** 1-D typed `list[T]` arrays are supported; nested multi-dimensional PostgreSQL arrays are not.

---

## Still a great fit?

If you are building a greenfield async Python service on modern PostgreSQL — and you want **1-RTT wire pipelines**, **constant prepared-statement shapes**, **compile-time join/DML safety**, and **SQL AST branch coverage proven against live PostgreSQL** — start with the [Quickstart](first-shift.md) or run the 60-second standalone sandbox ([`examples/try_pgdorm.py`](../../examples/try_pgdorm.py)).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Why pgdorm?](why-pgdorm.md) | [House Rules & Error Fixes →](house-rules-and-errors.md) |
<!-- /dorm:nav -->
