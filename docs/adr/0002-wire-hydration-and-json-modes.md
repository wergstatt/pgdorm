# Direct Slot Hydration and Dual-Mode JSON Execution

To deliver low-overhead row materialization and honest client/server JSON performance across PostgreSQL 18+, `pgdorm` hydrates `pg.Table` models directly from PostgreSQL v3 binary `DataRow` frames into CPython slot descriptors (**Direct Slot Hydration**), defaults `json()` / `json_one()` to **Wire JSON Transcoding** (`mode="client"`), and offers opt-in **Server JSON Aggregation** (`mode="server"`, binary `json` OID `114`) while reporting Client and Server hardware instructions separately in benchmarks.

## Considered Options

- **Arrow-First Row Hydration (Rejected for `pg.Table`):** Routing row-oriented ORM queries through Apache Arrow record batches adds columnar buffer transposition and extra allocation overhead when the caller wants individual Python model instances. `copy_to_arrow` remains dedicated to zero-copy columnar pipelines (Polars, DuckDB, analytics) where Arrow is the native target.
- **Intermediate Value Trees / Dict Unpacking (Rejected):** Decoding binary wire cells into intermediate Rust `Value` enums or Python `dict` objects and then calling `__init__(**kwargs)` doubles allocation and attribute-lookup work. Single-pass `tp_alloc` + `Py_tp_descr_set` slot writes eliminate both the intermediate representation and `__dict__` overhead.
- **Server-Only JSON via `jsonb` (OID `3802`) (Rejected):** Always aggregating JSON on PostgreSQL shifts CPU work onto the database server and inflates wire payloads compared to binary `DataRow` frames. Moreover, `jsonb` parses, deduplicates, and re-serializes keys on the server, whereas binary `json` (OID `114`) emits UTF-8 bytes directly from `row_to_json` / `json_agg`.
- **Client-Only JSON (Insufficient):** For HTTP endpoints that forward large JSON responses without touching fields in Python, **Server JSON Aggregation** minimizes client CPU instructions in a single round trip when the database has spare compute headroom.

## Consequences

- **Direct Slot Hydration for `pg.Table`:** `all()`, `one()`, and `one_or_none()` decode binary wire cells straight into `__slots__`-backed CPython descriptors in one pass, keeping per-row memory compact and predictable.
- **Columnar Separation:** `copy_to_arrow` stays the dedicated zero-copy path for analytical workloads without penalizing OLTP row hydration.
- **Default `mode="client"` (`Wire JSON Transcoding`):** `json()` and `json_one()` stream binary `DataRow` frames directly into a single UTF-8 JSON byte buffer on the client, preserving compact binary wire payloads, exact quoted `NUMERIC` values, and minimal PostgreSQL CPU usage.
- **Opt-In `mode="server"` (`Server JSON Aggregation`):** Callers can explicitly request `mode="server"` to wrap the compiled query in `row_to_json` / `json_agg` over binary `json` (OID `114`), trading server CPU and wire bytes for minimal client instructions in 1 RTT.
- **Honest Dual-Side Benchmarking:** Benchmark reports split hardware instructions into **Client** and **Server** segments so neither mode can hide work on the other side of the socket.
