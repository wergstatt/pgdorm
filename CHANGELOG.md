# Changelog

All notable changes to `pgdorm` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (with PEP 440 pre-release tags such as `0.1.0a1` / `0.1.0rc1`).

## [Unreleased]

### Fixed
- **Transaction-Pooled Catalog Reads & Migration DDL:** Transaction-mode pools omit the `-c search_path` startup option, so the server fell back to `"$user", public`: `format_type()` schema-qualified the audited schema's types (native enums were reported as `CUSTOM_OR_EXTENSION_TYPE` instead of `PG_NATIVE_ENUM`, and onboarding captures drifted), and DDL with unqualified custom types (`pg.CustomType(pg_type='"Role"')`) failed with `42704`. `introspect_schema`, `audit_schema`, expression canonicalization, and transactional migration groups now pin the pool's `search_path` transaction-locally, fused into the existing BEGIN/COMMIT flush (0 extra RTTs). This clears the `integration-pgbouncer` failures that blocked the v0.2.1 release pipeline.

### Changed
- **Faster CI Pipelines:** Rust jobs reuse the `rust:1` image's preinstalled toolchain (`RUSTUP_TOOLCHAIN=$RUST_VERSION`) instead of letting `rust-toolchain.toml` re-download `stable` in every job. Rust caches are per job (`rust-<epoch>-<job>`, `CARGO_INCREMENTAL=0`, no `registry/src`), so release wheels stop recompiling all dependencies and jobs stop evicting each other's artifacts. Only `python-lint` uploads the uv cache (pruned via `uv cache prune --ci`); `build-sdist` no longer restores the Rust cache or installs zig; and `verify-release` itself is now the one-click release button, replacing the separate `release` echo job.

## [0.2.1] - 2026-11-28

First published `0.2.x` release (superseding the untagged `0.2.0` candidate below with DinD CI test fixes and strict release gating).

### Fixed
- **DinD CI Onboarding Harness:** Switched `tests/test_support/onboarding.py` from shelling out to the `docker` CLI binary (`docker exec -i ... psql`) to using the `docker` Python SDK (`put_archive` + `exec_run`), fixing 28 failures across `integration-pg18`, `integration-pg19`, and `integration-pgbouncer` in Docker-in-Docker CI runners.
- **Strict Release & Pages Pipeline Gating:** Moved release artifact builds (`build-sdist`, `build-wheel-linux-x86_64`, `build-wheel-linux-aarch64`) into a post-test `package` stage, moved `release-smoke-test` into a `verify` stage, and gated GitLab `pages` on `release-smoke-test` so neither release artifacts nor documentation deploys run if any lint, build, or test job fails.

## [0.2.0] - 2026-11-28

### Added
- **Assimilation & Onboarding Engine (`pgdorm.migrate`):** Full live-catalog auditing (`audit_schema` / `pgdorm audit-schema`), compliant Python 3.15+ model codegen (`scaffold_from_db` / `pgdorm scaffold`), `AdoptionMap` exact-target planning (`adopt-plan`), rename impact analysis, typed `OperationDependency` topological ordering with `apply_ops` replay, and atomic external-transaction bridge (`execute_plan_tx` / `finalize_external`) for views, triggers, and routines.
- **Zero-DDL Bind Mode (`--mode bind`) & Modernization Options:** Bind untouched legacy/shared PostgreSQL schemas directly with zero DDL (`strict_pk=False`, ordered `pk_order`, `preserved_constraints`, `plan_migration().ops == ()`), or use the default `--mode assimilate` with optional zero-rewrite `--modernize` (`SERIAL` → `IDENTITY`, `gen_random_uuid()` → `uuidv7()`) and `--surrogate-pk uuidv7`.
- **PostgreSQL Types & Constraints:** Added `pg.Timestamp` (`TIMESTAMP WITHOUT TIME ZONE`), `ReferentialAction` `"set_default"`, declarative column defaults, unmanaged GIN/expression/INCLUDE index protection, `ignore_tables`, `AddPrimaryKey`, schema-qualified DDL propagation (`Table(..., schema=...)`), partitioned `AddUnique`, and primary-key drift detection.
- **Arrow `COPY BINARY` Ingest Codecs (`pgdorm-wire`):** Added native binary `COPY FROM STDIN` encoding for `DATE`, `TIME`, naive `TIMESTAMP`, and `INET` (IPv4/IPv6 + optional CIDR prefix) Arrow columns.
- **Pure-Rust Layered SVG ERD (`pg.to_svg_erd()`):** Deterministic left-to-right Sugiyama-lite layering with 16 barycenter crossing-minimization sweeps, inline `→ *_type` lookup badges + dedicated Lookup Types strip, fixed crow's-foot cardinality & optionality markers, composite FK anchors, light/dark `prefers-color-scheme` CSS tokens, namespaced IDs, `<title>`/`<desc>`, and legend bar.
- **Real-World Benchmark Schemas & Upstream ORM Benchmarks:** Live PG 18 corpus gate (`pgbench`, derived-from-TPC-C, `pagila`, `chinook`) documented under Assimilation Pathway C, plus direct execution of upstream `tortoise/orm-benchmarks` peer suites alongside `pgdorm` ([bench/orm_benchmarks/](bench/orm_benchmarks/run.py)) surfaced via a featured tile and 4 breakdown charts on `docs/benchmarks/`.
- **Modular `pgdorm.migrate` Subpackages & Generated Architecture Maps:** Split `pgdorm.migrate` into 5 cleanly layered subpackages (`_catalog`, `_plan`, `_exec`, `_assimilate`, `_cli`), enforced 6 declarative `import-linter` contracts in `pyproject.toml`, and replaced hand-drawn `tests/imports.svg` with `tools/archmap` (`grimp`, `cargo-modules`, Graphviz, `complexipy`), a module/complexity budget ratchet, collapsible `tests/README.md` tier inventory, and the Backstage Architecture & Code Health page (`docs/backstage/architecture.md`).

### Fixed
- **P0/P1 Migration Correctness:** Skipped `pg_get_functiondef` on aggregates (`prokind = 'a'`), classified FK/PK/UNIQUE `DropConstraint` and existing-table `AddColumn(identity=True)` as `BREAKING` hazards, fixed `2BP01` FK/PK swap ordering and real constraint-name resolution, batched transactional DDL per `RunPython` segment atomically before deferring `CONCURRENTLY` steps, preserved `pg_constraint.conkey` composite PK order (eliminating false `UNINDEXED_FK` findings), filtered inherited partition constraints (`conparentid = 0`), preserved partition keys in PK during `add_surrogate`, preserved quoted mixed-case PG types and `character(n)`/`time`/`numeric(p)` normalization, and fixed `singularize_ident` edge cases.
- **Benchmark Harness & Docs Accuracy:** Added `WHERE toplevel` to `pg_stat_statements` server-time queries (eliminating 2× double-counting on `COPY (SELECT ...)`), corrected published benchmark accuracy caveats, and applied cast/accessibility polish across *The Elephant Dormitory*.

### Changed
- **Runtime Hot-Path Optimization:** Cached single-PK `pool.get()` templates via `WeakKeyDictionary` + `RustExpr.param_slot`, replaced `@asynccontextmanager` on `Pool.transaction`, `ReadPool.read_transaction`, and `Pool.pipeline` with slotted async context managers, skipped the redundant post-`pipeline(commit=True)` Tokio commit hop, and trimmed `BoundQuery` binding overhead.

## [0.1.0] - 2026-11-28

### Added
- Rust core (`pgdorm-ir`, `pgdorm-compiler`, `pgdorm-wire`, `pgdorm-py`) with PyO3 `abi3t-py315` bindings (single wheel for both GIL and free-threaded Python 3.15+) and minimal runtime footprint (`pydantic` lazy-imported via PEP 810).
- Layered Python 3.15+ public API (`pgdorm`, `pgdorm.model`, `pgdorm.query`, `pgdorm.runtime`, `pgdorm.migrate`, `pgdorm.typing`, `pgdorm.testing`) with PEP 561 `py.typed` marker, PEP 747 `TypeForm`, PEP 814 `frozendict`, PEP 800 `@disjoint_base`, and zero-`Any` `.pyi` stubs.
- PostgreSQL 18+ features: `UUIDv7`, `RETURNING OLD/NEW`, `WITHOUT OVERLAPS` temporal keys, STI/CTI inheritance, `MERGE`, `pg_temp` staging, `LATERAL` JSONB, recursive CTEs, `ROLLUP`/`CUBE`/`GROUPING SETS`/`QUALIFY`, RLS, partitioning, `LISTEN`/`NOTIFY`, online migrations CLI (`pgdorm`), PgBouncer transaction-pooling mode, and zero-copy Arrow streaming.
- *The Elephant Dormitory* interactive MkDocs tutorial book with 20 PostgreSQL-verified examples and pure-Rust SVG ERD generation.
