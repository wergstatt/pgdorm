---
name: pgdorm-testing
description: Write 0-mock PostgreSQL integration tests with disposable schemas and SQL AST branch coverage in pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Testing & SQL Coverage

Use `pgtest.make_db_fixtures` for fast isolated PostgreSQL schemas and `pgtest.assert_compiles` for unit assertions.

```python
import pgdorm as pg
import pgdorm.testing as pgtest


def verify_shape(table: type[pg.Table]) -> None:
    compiled = pg.compile(pg.select(table))
    assert "SELECT" in compiled.sql
    assert pgtest.normalize_sql_for_docs(compiled.sql)
```

## What `pgdorm` Intentionally Does Not Do

- No database mocking frameworks; integration tests run against real PostgreSQL 18+ instances.
- No raw SQL strings (`pg.raw` is intentionally absent).
