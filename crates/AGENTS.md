# crates/AGENTS.md — Rust Core & PyO3 FFI Conventions

This guide applies to all workspace crates under `crates/`:
- `pgdorm-ir` — schema IR, identifier quoting/clamping, typed `IrError`
- `pgdorm-erd` — pure-Rust SVG ERD layout engine
- `pgdorm-compiler` — `SqlWriter`, AST, DDL/DML/SELECT emitters, `ShapeHash`, SQL branch coverage probes
- `pgdorm-wire` — Tokio PG v3 binary wire protocol, pipelining, pool, streaming Arrow `COPY`, `WireError`
- `pgdorm-py` — PyO3 (`abi3t-py315`) FFI specs & slot/JSON/Arrow hydration (`hydrate.rs`)
- `pgdorm-wirecov` — PG wire SQL parser & coverage proxy

## Fast Inner Loop

Iterate inside the edited crate before rebuilding the Python extension:

```bash
PATH="/opt/homebrew/opt/rustup/bin:$PATH" cargo test -p pgdorm-wire
PATH="/opt/homebrew/opt/rustup/bin:$PATH" cargo clippy -p pgdorm-wire --all-targets -- -D warnings
PATH="/opt/homebrew/opt/rustup/bin:$PATH" cargo fmt -p pgdorm-wire -- --check
```

Rebuild the Python extension only when crossing into Python tests:

```bash
PATH="/opt/homebrew/opt/rustup/bin:$PATH" uv run --no-sync maturin develop
```

## Clippy, Error & Formatting Discipline

- Workspace denies: `unused_crate_dependencies`, `std::sync::Mutex` (use `parking_lot::Mutex`), `format_push_string`, `unwrap_used`, `too_many_arguments`, `cognitive_complexity`, and `too_many_lines` (> 100 lines; test targets exempt).
- Centralize SQL identifier quoting and 63-byte clamping in `pgdorm_ir::{quote_ident, push_quoted_ident, clamp_pg_ident}` using `SqlWriter` + `itoa`.
- Return typed `thiserror::Error` enums (`IrError`, `WireError`) at crate boundaries.
- **Canonical SQL formatting:** Clause-per-line uppercase keywords/types, lowercase function calls (`count(*)`, `coalesce(...)`, `cast(x AS INTEGER)`), 2-space indent for >3-column projections / multi-field `SET` / `MERGE` arms, and optional trailing `\n/* op:<area>.<op> */` when `.tag(...)` is set.

## PG 18/19 Wire & 1-RTT Invariants

- Baseline is `server_version_num >= 180_000`; PG 19+ features (`>= 190_000`) must be capability-gated before hitting the wire.
- Emit `= ANY($1)` (never variable-length `IN ($1, ..., $N)`) so PostgreSQL caches one prepared plan per shape; bulk-insert via `UNNEST(...) WITH ORDINALITY ORDER BY u.ord`.
- Fuse lazy `BEGIN`, transaction-scoped `set_config(..., true)`, `pg_temp` staging (`ON COMMIT DELETE ROWS` on direct pools, `ON COMMIT DROP` on transaction poolers), and `COMMIT` into single-`Sync` pipelines.
- **PgBouncer / `PoolMode.TRANSACTION`:** Omit startup `options` (`08P01`), reject `OnCommit::DeleteRows` and `after_connect`, run schema-qualified `CONCURRENTLY` DDL bare (no session `SET search_path`), and support `prepared_statements = false`.
- Always send `Execute { max_rows: 0 }` (preserves parallel workers) and eager `Close(Portal)` before `Sync`.

## PyO3 FFI Boundary (`pgdorm-py`)

- Keep every FFI boundary call `<= 8` args+kwargs via `#[derive(FromPyObject)]` specs.
- Maintain exact field & signature parity between `crates/pgdorm-py/src/` and `python/pgdorm/_pgdorm.pyi` (zero `Any`, zero dead public symbols).
- Because CodeGraph's Tree-sitter parser cannot link `#[pyfunction]`/`#[pyclass]` across FFI, run `codegraph query <symbol>` or `uv run --no-sync python tools/impact.py --files <changed>` whenever modifying FFI symbols.

## Rust Coverage & Snapshots

- `tools/rust_cov_check.py --diff-base auto` enforces per-crate floors, `>= 90%` diff coverage (`rust_diff_cov`), zero 0%-covered new files, and non-lowering of floors.
- Use `insta` full-SQL snapshots, `proptest`, and the sanctioned loopback `TcpListener` fault injector in `crates/pgdorm-wire/tests/protocol_faults/`.
