---
name: pgdorm-testing
description: Write fast, zero-mock PostgreSQL tests using isolated_db, make_factory, create, build, composable assert_matches matchers, sql_coverage, assert_rls_coverage, and vet_plans.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Testing & Static Verification

Test every repository against real PostgreSQL 18/19 with zero mocking and automated SQL + planner guardrails (`import pgdorm.testing as pgdt`).

## Core Idioms

- **Zero-Mock Isolated Fixtures:** Register `make_db_fixtures(SCHEMA)` in `conftest.py` (or use `isolated_db`) to give every test a fast, isolated PostgreSQL schema in milliseconds.
- **Graph-Aware Test Factories:** Use `pgdt.make_factory(Table, defaults=...)` for reusable factories, `await pgdt.create(db, Table, ...)` for one-shot inserts that topologically create any missing required FK parents (sharing non-unique parents in `create_many` and taking a 1-RTT fast path when no parents need creating), and `pgdt.build(Table, ...)` for unsaved rows without touching PostgreSQL.
- **Partial Assertions & Composable Matchers:** Assert only the fields a test cares about with `pgdt.assert_matches(actual, ...)` (mapping, sequence, regex, predicate, or keyword fields), composing matchers via `&`, `|`, and `~` (`pgdt.instance_of`, `pgdt.unordered`, `pgdt.contains`, `~pgdt.contains(...)`, `pgdt.each`, `pgdt.gt`/`pgdt.ge`/`pgdt.lt`/`pgdt.le`, `pgdt.ne`, `pgdt.is_`, `pgdt.not_none`, `pgdt.any_of`, `pgdt.has_length`, `pgdt.matching`, `pgdt.anything`).
- **100% SQL AST Branch Coverage:** Wrap test suites with `sql_coverage` (`pgdorm.testing.sql_coverage`) to verify that every compiled SQL predicate branch and DML path executes against real PostgreSQL.
- **RLS Coverage Enforcement:** Run `await pgdt.assert_rls_coverage(pool, SCHEMA)` to ensure every RLS-enabled table has active policies verified under non-superuser roles.
- **Batch Planner Vetting:** Gate critical queries in CI against sequential scans, high startup costs, or temp-block spills with `await pgdt.vet_plans(pool, queries, policy=pgd.ExplainPolicy(forbid_seq_scan=True))`.

```python
import pgdorm as pgd
import pgdorm.testing as pgdt


async def test_document_listing_and_factory_matchers(db: pgd.Pool) -> None:
    draft = pgdt.build(Document, title="Draft")
    doc_factory = pgdt.make_factory(Document, defaults={"tags": ["public"]})
    docs = await doc_factory.create_many(
        db,
        [{"title": "Welcome"}, {"title": "Changelog"}],
    )
    single = await pgdt.create(db, Document, title="Release Notes")

    pgdt.assert_matches(draft, title="Draft")
    pgdt.assert_matches(
        single,
        pgdt.instance_of(
            Document,
            title=pgdt.contains("Release") & ~pgdt.contains("Draft"),
        ),
    )
    pgdt.assert_matches(
        [d.title for d in docs],
        pgdt.unordered(["Changelog", "Welcome"]),
    )

    report = await pgdt.vet_plans(
        db,
        [pgd.select(Document).where(Document.workspace_id == docs[0].workspace_id)],
        policy=pgd.ExplainPolicy(forbid_seq_scan=True),
    )
    assert report.ok
```

## What `pgdorm` Intentionally Does Not Do

- **No SQLite or in-memory fake database:** PostgreSQL semantics (indexes, planner choices, `MERGE`, RLS, `UNNEST`, `RETURNING OLD/NEW`) cannot be faithfully emulated by SQLite or mocks.
- **No `unittest.mock` database doubles:** Test against an isolated local or container PostgreSQL 18/19 instance using `make_db_fixtures(SCHEMA)`.
