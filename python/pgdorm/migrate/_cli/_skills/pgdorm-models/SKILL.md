---
name: pgdorm-models
description: Define typed PostgreSQL 18+ Table, TypeTable, constraints, RBAC/RLS, and Registry schemas in pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Models & Schema Design

Declare PostgreSQL tables as slotted `pg.Table` subclasses with `pg.Col[T]` annotations and register them in a single `pg.Registry`.

```python
import pgdorm as pg


class StatusType(pg.TypeTable, schema="app"):
    OPEN = 1
    CLOSED = 2


class Account(pg.Table, schema="app"):
    account_id: pg.Col[int] = pg.pk()
    email: pg.Col[str] = pg.col(unique=True)
    status_type_id: pg.Col[int] = pg.fk(StatusType)
    created_at: pg.Col[str] = pg.created_at()


SCHEMA = pg.Registry(StatusType, Account)
```

## What `pgdorm` Intentionally Does Not Do

- No raw SQL escape hatches (`pg.raw` does not exist): express checks, defaults, and policies via typed expressions.
- No implicit mutable state tracking or lazy relationship loading; every column and constraint is explicit and statically typed.
