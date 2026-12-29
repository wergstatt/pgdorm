---
name: pgdorm-models
description: Define typed PostgreSQL 18+ Table, TypeTable, constraints, RBAC/RLS, and Registry schemas in pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Models & Schema Design

Declare PostgreSQL tables as lightweight `__slots__` `pg.Table` subclasses with `pg.Col[T]` annotations and register them in a single `pg.Registry`. Use `pg.generated(lambda t: ...)` for inline virtual/stored columns, `pg.partition_key(strategy=...)` for inline partitioning, and `pg.Create[T]` / `pg.Patch[T]` (supporting both `pg.UNSET` and `pydantic.MISSING`) for Pydantic v2 API DTOs.

```python
from datetime import datetime

import pgdorm as pg


class StatusType(pg.TypeTable, schema="app"):
    OPEN = 1
    CLOSED = 2


class Account(pg.Table, schema="app"):
    account_id: pg.Col[int] = pg.pk()
    email: pg.Col[str] = pg.col(unique=True)
    email_lower: pg.Col[str] = pg.generated(lambda t: t.email.lower())
    status_type_id: pg.Col[int] = pg.fk(StatusType, on_delete=pg.enums.OnDelete.RESTRICT)
    created_at: pg.Col[datetime] = pg.created_at()


SCHEMA = pg.Registry(StatusType, Account)
```

## What `pgdorm` Intentionally Does Not Do

- No raw SQL escape hatches (`pg.raw` does not exist): express checks, defaults, and policies via typed expressions.
- No implicit mutable state tracking or lazy relationship loading; every column and constraint is explicit and statically typed.
- No SQL JSON querying or JSONB GIN indexing: `pg.jsonb()` stores and loads whole typed models only; promote any field you need to filter or index into a real column next to the document.
