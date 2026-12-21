# crates/AGENTS.md — Rust Core & PyO3 FFI Conventions

This guide applies to all workspace crates under `crates/`:
- `pgdorm-ir` — schema IR, identifier quoting/clamping, typed `IrError`
- `pgdorm-erd` — pure-Rust SVG ERD layout engine
- `pgdorm-compiler` — `SqlWriter`, AST, DDL/DML/SELECT emitters, `ShapeHash`, SQL branch coverage probes
- `pgdorm-wire` — Tokio PG v3 binary wire protocol, pipelining, pool, native binary `PGCOPY` & text `COPY FROM STDIN` (`copy_in`), `WireError`
- `pgdorm-py` — PyO3 (`abi3t-py315`) FFI specs & slot/JSON hydration (`hydrate.rs`)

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

- Workspace denies: `unused_crate_dependencies`, `std::sync::Mutex` (use `parking_lot::Mutex`), `format_push_string`, `unwrap_used`, `too_many_arguments`, `cognitive_complexity`, and `too_many_lines` (> 100 lines, enforced under `--all-targets` including integration tests).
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

- Keep every FFI boundary call `<= 8` args+kwargs via `#[derive(FromPyObject)]` specs; note that PyO3 Rust parameter names define the Python keyword-argument surface (`#[pyo3(signature = ...)]`).
- Maintain exact 3-way field & signature parity across `crates/pgdorm-py/src/` (`#[derive(FromPyObject)]`), `python/pgdorm/_pgdorm.pyi` (zero `Any`, zero dead public symbols), and Python spec dataclasses — enforced in `<20ms` without a wheel rebuild by `tests/architecture/test_typing_invariants.py` (`test_rust_py_import_targets_exist` in `test_invariants.py` also verifies every `py.import("pgdorm.*")` target).
- Run `pgdorm-codegraph impact <symbol>` (which traverses `FFI_BINDS` natively across `_pgdorm.pyi` ↔ `crates/pgdorm-py/src/`) or `uv run --no-sync python tools/impact.py --files <changed>` whenever modifying FFI symbols.

## Rust Coverage, Workspaces & Snapshots

- In parallel `/tmp/pgdorm-ws/<ws>` checkouts, always set `CARGO_TARGET_DIR=/tmp/pgdorm-ws/<ws>/target` to prevent build-lock contention and stale `.so` artifacts.
- `tools/rust_cov_check.py --diff-base auto` enforces per-crate floors, `>= 90%` diff coverage (`rust_diff_cov`), zero 0%-covered new files, and non-lowering of floors.
- Use `insta` full-SQL snapshots (for split integration test modules, pin `insta::with_settings!({ snapshot_path => "../snapshots", prepend_module_to_snapshot => false }, ...)`), `proptest`, and the sanctioned loopback `TcpListener` fault injector in `crates/pgdorm-wire/tests/protocol_faults/`.
