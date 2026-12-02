# pgdorm

A PostgreSQL-first object-relational mapping context for defining, binding, querying, and evolving relational schemas with deterministic plans and zero raw SQL.

## Language

**Zero-DDL Bind**:
Attaching typed domain models to an existing database schema without issuing any schema-changing statements.
_Avoid_: Live import, passive attach, read-only sync

**Assimilation**:
The progressive adoption of an existing database into managed domain models, starting from a **Zero-DDL Bind** and moving up the **Adoption Ladder** until full convergence.
_Avoid_: Legacy migration, schema takeover, onboarding

**TypeTable**:
A dedicated lookup table of enumerated integer codes and names serving as the sole managed database enum representation, replacing string discriminators and enabling transactional category additions, renames, and removals without table rewrites.
_Avoid_: Enum table, lookup entity, code table

**ShapeHash**:
A deterministic structural fingerprint of a compiled query's canonical form, independent of bound parameter values, used to guarantee constant prepared-statement cardinality.
_Avoid_: Query hash, SQL fingerprint, cache key

**Adoption Ladder**:
The ordered progression of proving rungs—from schema audit and **Zero-DDL Bind** through fresh build, migration replay, and live application ports—used to verify **Assimilation** on real-world schemas.
_Avoid_: Compatibility matrix, test tiers, migration checklist

**Giant Suite**:
An upstream open-source project's own test battery or multi-revision migration chain bound against the ORM to prove real-world behavioral and schema-evolution parity.
_Avoid_: Third-party tests, external fixtures, vendor suite

**Online Plan**:
A schema-evolution plan composed exclusively of lock-safe PostgreSQL operations that preserve concurrent reads and writes without blocking production traffic.
_Avoid_: Zero-downtime migration, safe DDL, non-blocking diff

**Hero Moment**:
A measurable simplification—such as collapsing multi-round-trip workflows into a single pipelined round trip or eliminating lock-inducing rewrites—that justifies adopting a PostgreSQL-specialized model over a general-purpose persistence layer.
_Avoid_: Selling point, showcase, killer feature

**Direct Slot Hydration**:
Decoding PostgreSQL v3 binary wire cells straight into CPython `tp_alloc` + `Py_tp_descr_set` slot descriptors in a single pass without intermediate Rust `Value` trees, Python attribute dictionaries, or tuple call frames.
_Avoid_: ORM mapping, dict unpacking, two-pass deserialization

**Wire JSON Transcoding**:
Streaming PostgreSQL binary `DataRow` frames directly into a single UTF-8 JSON byte buffer on the client without materializing Python objects, trading tiny client CPU work for compact binary wire payloads and zero database JSON overhead.
_Avoid_: Client serialization, dict-to-JSON

**Server JSON Aggregation**:
Wrapping a compiled query in PostgreSQL `row_to_json` / `json_agg` (OID `114` binary `json`) so the database emits a ready-to-forward UTF-8 JSON payload in 1 RTT, minimizing client CPU instructions at the cost of server instructions and wire bytes.
_Avoid_: Raw JSON SQL, JSONB dump

**View Dependency Hazard**:
A pre-flight migration blocker raised when `pg_depend` reveals unmanaged views or materialized views referencing a table or column targeted by `DROP` or type alteration.
_Avoid_: Cascade drop, automatic view rewrite

**Lateral Subquery**:
A correlated `JOIN LATERAL (...) ON TRUE` subquery (`Select.join_lateral`) that references columns from preceding `FROM` items for O(W·K) index-backed Top-K per group.
_Avoid_: Correlated loop, nested subquery

**Data-Modifying CTE**:
A PostgreSQL writable `WITH` clause (`pg.write_cte` / `WriteCte`) that executes an `INSERT`, `UPDATE`, or `DELETE` with `RETURNING` and feeds its output rows into a downstream query in a single statement.
_Avoid_: Writable subquery, multi-statement mutation
