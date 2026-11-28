# Changelog

All notable changes to `pgdorm` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (with PEP 440 pre-release tags such as `0.1.0a1` / `0.1.0rc1`).

## [Unreleased]

## [0.1.0] - 2026-11-28

### Added
- Rust core (`pgdorm-ir`, `pgdorm-compiler`, `pgdorm-wire`, `pgdorm-py`) with PyO3 `abi3t-py315` bindings (single wheel for both GIL and free-threaded Python 3.15+) and minimal runtime footprint (`pydantic` lazy-imported via PEP 810).
- Layered Python 3.15+ public API (`pgdorm`, `pgdorm.model`, `pgdorm.query`, `pgdorm.runtime`, `pgdorm.migrate`, `pgdorm.typing`, `pgdorm.testing`) with PEP 561 `py.typed` marker, PEP 747 `TypeForm`, PEP 814 `frozendict`, PEP 800 `@disjoint_base`, and zero-`Any` `.pyi` stubs.
- PostgreSQL 18+ features: `UUIDv7`, `RETURNING OLD/NEW`, `WITHOUT OVERLAPS` temporal keys, STI/CTI inheritance, `MERGE`, `pg_temp` staging, `LATERAL` JSONB, recursive CTEs, `ROLLUP`/`CUBE`/`GROUPING SETS`/`QUALIFY`, RLS, partitioning, `LISTEN`/`NOTIFY`, online migrations CLI (`pgdorm`), PgBouncer transaction-pooling mode, and zero-copy Arrow streaming.
- *The Elephant Dormitory* interactive MkDocs tutorial book with 20 PostgreSQL-verified examples and pure-Rust SVG ERD generation.
