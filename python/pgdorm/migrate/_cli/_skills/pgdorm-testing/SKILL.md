---
name: pgdorm-testing
description: Write fast, zero-mock PostgreSQL tests using isolated_db, sql_coverage, assert_rls_coverage, assert_matches, and vet_plans.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Testing & Static Verification

Test every repository against real PostgreSQL 18/19 with zero mocking and automated SQL + planner guardrails (`import pgdorm.testing as pgtest`).

## Core Idioms

- **Zero-Mock Isolated Fixtures:** Register `make_db_fixtures(SCHEMA)` in `conftest.py` (or use `isolated_db`) to give every test a fast, isolated PostgreSQL schema in milliseconds.
- **100% SQL AST Branch Coverage:** Wrap test suites with `sql_coverage` (`pgdorm.testing.sql_coverage`) to verify that every compiled SQL predicate branch and DML path executes against real PostgreSQL.
- **RLS Coverage Enforcement:** Run `await pgtest.assert_rls_coverage(pool, SCHEMA)` to ensure every RLS-enabled table has active policies verified under non-superuser roles.
- **Partial Row & DTO Assertions:** Assert only the fields a test cares about (ignoring generated IDs/timestamps) with `pgtest.assert_matches(row, {"title": "Welcome", "workspace_id": ws.workspace_id})`.
- **Batch Planner Vetting:** Gate critical queries in CI against sequential scans, high startup costs, or temp-block spills with `await pgtest.vet_plans(pool, queries, policy=pg.ExplainPolicy(forbid_seq_scan=True))`.

```python
import pgdorm as pg
import pgdorm.testing as pgtest


async def test_document_listing_uses_index(db: pg.Pool) -> None:
    report = await pgtest.vet_plans(
        db,
        [pg.select(Document).where(Document.workspace_id == 1)],
        policy=pg.ExplainPolicy(forbid_seq_scan=True),
    )
    assert report.ok
```

## What `pgdorm` Intentionally Does Not Do

- **No SQLite or in-memory fake database:** PostgreSQL semantics (indexes, planner choices, `MERGE`, RLS, `UNNEST`, `RETURNING OLD/NEW`) cannot be faithfully emulated by SQLite or mocks.
- **No `unittest.mock` database doubles:** Test against an isolated local or container PostgreSQL 18/19 instance using `make_db_fixtures(SCHEMA)`.
- **No implicit fixture factories yet:** Build explicit domain rows directly with `Table(...)` / `Create[T]` and `tx.insert(...)` (or shared helper functions in your test suite).
