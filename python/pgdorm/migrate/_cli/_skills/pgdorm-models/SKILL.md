---
name: pgdorm-models
description: Define PostgreSQL 18+ tables, TypeTables, columns, constraints, RLS policies, and Registries with pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Models & Schema Design

Model relational PostgreSQL 18+ schemas declaratively with `pgdorm` (`import pgdorm as pg`).

## Core Idioms

- **Tables & Primary Keys:** Subclass `pg.Table` with an explicit `schema="..."`. Primary keys follow `<table_name>_id` and use `pg.pk()` (PG `GENERATED ALWAYS AS IDENTITY`).
- **Foreign Keys:** Declare `pg.fk(Parent, on_delete=pg.enums.OnDelete.CASCADE)` (auto-indexed by default via `pg.FkOptions(auto_index=True)`). Use `pg.self_fk(...)` for self-references and `pg.logical_fk(...)` only when cross-boundary enforcement is intentionally disabled.
- **Lookup Enums (`TypeTable`):** Prefer `pg.TypeTable` (small integer/text lookup tables synced into PostgreSQL) over brittle `CREATE TYPE ... AS ENUM` for evolving vocabularies.
- **Managed Columns:** Use `pg.public_id()`, `pg.created_at()`, `pg.updated_at(ignore=(cls.last_seen_at,))`, and `pg.generated(...)` (PG 18 virtual/stored generated columns).
- **Comments & Tooling:** Pass `comment="..."` on `pg.Table` subclasses and `pg.col(..., comment=...)`; comments propagate to PostgreSQL DDL, Pydantic JSON Schema (`pg.Create[T]` / `pg.Patch[T]`), and `pgdorm[codegraph]`.
- **Row-Level Security:** Declare policies in `@classmethod def __policies__(cls) -> tuple[pg.Policy, ...]`. Delegate child-table RLS cleanly to a parent table via `pg.policy_of(Parent, cmd=pg.enums.PolicyCmd.SELECT)`.
- **Single-Source Registry:** Collect tables, roles, and settings in `SCHEMA = pg.Registry(...)`. Call `SCHEMA.describe()` for a compact semantic schema overview (`to_dict()` / `to_markdown()`).

```python
from datetime import datetime

import pgdorm as pg
from pgdorm import Col


class Workspace(pg.Table, schema="app", comment="Tenant root"):
    workspace_id: Col[int] = pg.pk()
    slug: Col[str] = pg.col(unique=True, comment="URL-safe identifier")


class Document(pg.Table, schema="app"):
    document_id: Col[int] = pg.pk()
    workspace_id: Col[int] = pg.fk(Workspace, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str]
    updated_at: Col[datetime] = pg.updated_at()


SCHEMA = pg.Registry(Workspace, Document)
```

## What `pgdorm` Intentionally Does Not Do

- **No implicit lazy relationships:** Foreign keys never trigger hidden queries on attribute access; load related rows explicitly with `pg.select(...).include(...).into(DTO)` or explicit joins.
- **No `defer=True` partial Table rows:** A hydrated `Table` instance always carries every declared column soundly. For wide tables, project columns explicitly with `.columns(...).into(SummaryDTO)`.
- **No untyped JSONB path DSL:** Prefer normalized relational columns and tables. When a genuinely schema-less payload is required, bind it to a typed model with `pg.jsonb(PayloadModel)`.
- **No dynamic string table/column remapping:** Python attribute names map 1-to-1 to PostgreSQL `snake_case` identifiers.
