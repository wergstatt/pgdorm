# Stability, SemVer & Platform Support Policy

This document defines what `pgdorm` treats as its stable public contract, how breaking changes and deprecations are handled before and after `1.0`, and which platforms receive official prebuilt wheels.

---

## 1. Public Facades Covered by Stability

`pgdorm` enforces strict package layering and exposes **six** public Python facades plus its CLIs:

| Surface | Stability scope |
| :--- | :--- |
| `pgdorm` | Tables, `TypeTable`, columns, constraints, typed query/DML builders, expressions, `Pool`, `DualPool`, `Transaction`, `Pipeline`, `Registry`, error classes, telemetry hooks |
| `pgdorm.migrate` | `MigrationApp`, `Migration`, `MigrationOp` dataclasses, `MigrationPolicy`, `LockPolicy`, runner functions (`plan_migration`, `sync_schema`, `upgrade_schema`, `baseline_schema`, `check_drift`, `migration_history`, `migration_steps`, `migration_events`), `MigrationRecord`, `PgClass` / `PgNamespace` catalog models |
| `pgdorm.typing` | Static typing protocols and generic aliases (`Select`, `Insert`, `Update`, `Delete`, `Merge`, `Executable`, etc.) |
| `pgdorm.enums` | Public `StrEnum` / `IntEnum` definitions (`OnDelete`, `PoolMode`, `OnCommit`, `GeneratedMode`, `IndexMethod`, `FrameBoundKind`, `FrameOffsetDir`, `UniqueNulls`, etc.) |
| `pgdorm.testing` | Local PostgreSQL helpers (`NativePgCluster`, `postgres_container`, `make_db_fixtures`), `TestDB`, `SqlCoverageRecorder`, pytest plugin hooks |
| `pgdorm.codegraph` | Repository indexing into PostgreSQL `_pgdc` schema, CoW workspace overlays, selective test runner, impact/trace/audit/viz helpers, 10-tool MCP server |
| `pgdorm` CLI | Built-in Typer CLI (`init`, `doctor`, `status`, `drift`, `plan`, `sync`, `baseline`, `adopt`, `migration new/render/upgrade/history/rebase/squash`, `skills install`) |
| `pgdorm-codegraph` CLI | Built-in Typer CLI (`init`, `sync`, `status`, `stats`, `query`, `explore`, `node`, `callers`, `callees`, `impact`, `affected`, `test`, `trace`, `schema`, `audit`, `viz`, `drop-workspace`, `serve`) |

### Out of scope (internal)

Any module, class, function, or attribute whose name starts with a leading underscore (`pgdorm._compat`, `pgdorm.model._*`, `pgdorm.query._*`, `pgdorm.runtime._*`, `pgdorm.migrate._*`, `pgdorm.codegraph._*`) is private and may change without notice in any release.

---

## 2. Semantic Versioning (Pre-1.0 & 1.0+)

### Pre-1.0 (`0.MINOR.PATCH`)

While `pgdorm` is in `0.x`:

- **Patch releases (`0.x.PATCH`)** contain bug fixes, performance improvements, and documentation updates without intentional breaking changes to public facades.
- **Minor releases (`0.MINOR.0`)** may introduce new features or deliberate breaking simplifications to public APIs or schema guardrails. Every breaking change is:
  - Verified against the automated public-API compatibility suite in CI,
  - Documented explicitly in the tagged GitLab Release notes (generated from Conventional Commits) with before/after upgrade guidance.

### 1.0 and beyond (`MAJOR.MINOR.PATCH`)

Once `pgdorm` reaches `1.0.0`:

- **Patch (`1.x.PATCH`)**: backwards-compatible bug fixes and security patches.
- **Minor (`1.MINOR.0`)**: backwards-compatible additions (new query primitives, additive PostgreSQL capability-gated features, new optional parameters with safe defaults).
- **Major (`MAJOR.0.0`)**: breaking changes to public facades, minimum PostgreSQL/Python baselines, or removal of previously deprecated APIs.

---

## 3. Deprecation Windows

- Deprecated public symbols emit a Python `DeprecationWarning` naming the exact replacement and are marked clearly in the API Reference.
- During `0.x`, deprecated symbols stay functional for at least **one minor release** before removal unless a critical correctness or security bug requires an immediate fail-closed break.
- From `1.0` onward, deprecated symbols remain supported for the remainder of the current major series and are removed only in the next major release.

---

## 4. Self-Hosted `_pgdm.migration_record` Ledger Contract

`pgdorm.migrate` stores its execution history, step audit, and event log in PostgreSQL under the reserved `_pgdm` schema:

- `_pgdm.migration_record` (PK `migration_record_id`, surfaced as `pgdm.MigrationRecord`)
- `_pgdm.migration_step_record` (PK `migration_step_record_id`, FK `migration_record_id`)
- `_pgdm.migration_event_record` (PK `migration_event_record_id`, FK `migration_record_id`)
- `_pgdm.ledger_layout` (layout fingerprint checked once per pool in 1 RTT)

`pgdm.ensure_pgdorm_schema(pool)` bootstraps and self-migrates `_pgdm` automatically. Ledger layout evolutions are designed to remain compatible with rolling blue/green deployments (`allow_newer_migrations=True`) so older application pods continue operating safely while newer revisions upgrade the schema.

---

## 5. PostgreSQL & Python Version Baseline

Exact supported minimum versions of **PostgreSQL** and **CPython** are maintained in one canonical place: [Quickstart — Requirements](first-shift.md#requirements).

- Features introduced by newer PostgreSQL major releases are **additive** and **capability-gated** against `server_version_num` before sending statements over the wire.
- Raising the minimum supported PostgreSQL or CPython version happens only at a deliberate minor bump (pre-1.0) or major bump (1.0+), accompanied by release notes.

---

## 6. Official Platform & Distribution Support

`pgdorm` ships as a **single universal pure-Python `py3-none-any` wheel** built on `psycopg>=3.3.10`, `pydantic>=2.14.2`, and lazy-loaded `typer>=0.29.1`, supporting both standard CPython (optionally with `pgdorm[binary]` for bundled Cython `pq: binary` + `libpq` wheels) and free-threaded `3.15t` CPython (pure `psycopg` + system `libpq`) without compiling `pgdorm` itself:

| Platform | Architecture | Wheel tag | Support status |
| :--- | :--- | :--- | :--- |
| **Linux (glibc & musl/Alpine)** | `x86_64`, `aarch64` | `py3-none-any` | **Officially supported** (CI-verified) |
| **macOS (Apple Silicon & Intel)** | `arm64`, `x86_64` | `py3-none-any` | **Officially supported** (CI-verified) |
| **Windows** | `x86_64`, `arm64` | `py3-none-any` | **Best-effort** (pure Python; CI tests POSIX Linux & macOS) |

Every tagged release is gated on building and smoke-testing the universal `py3-none-any` wheel and source distribution against both standard and free-threaded CPython concurrency suites before publishing.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Building Libraries on pgdorm](library-authors.md) |  |
<!-- /dorm:nav -->
