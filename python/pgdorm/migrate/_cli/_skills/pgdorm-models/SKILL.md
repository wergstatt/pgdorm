---
name: pgdorm-models
description: Define PostgreSQL 18+ tables, TypeTables, columns, constraints, RLS policies, and Registries with pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Models & Schema Design

Model relational PostgreSQL 18+ schemas declaratively with `pgdorm` (`import pgdorm as pgd`).

## Core Idioms

- **Tables & Primary Keys:** Subclass `pgd.Table` with an explicit `schema="..."`. Primary keys follow `<table_name>_id` and use `pgd.pk()` (PG `GENERATED ALWAYS AS IDENTITY`).
- **Foreign Keys:** Declare `pgd.fk(Parent, on_delete=pgd.enums.OnDelete.CASCADE)` (auto-indexed by default via `pgd.FkOptions(auto_index=True)`). Use `pgd.self_fk(...)` for self-references and `pgd.logical_fk(...)` only when cross-boundary enforcement is intentionally disabled.
- **Lookup Enums (`TypeTable`):** Prefer `pgd.TypeTable` (small integer/text lookup tables synced into PostgreSQL) over brittle `CREATE TYPE ... AS ENUM` for evolving vocabularies.
- **Managed Columns:** Use `pgd.public_id()`, `pgd.created_at()`, `pgd.updated_at(ignore=(cls.last_seen_at,))`, and `pgd.generated(...)` (PG 18 virtual/stored generated columns).
- **Comments & Tooling:** Pass `comment="..."` on `pgd.Table` subclasses and `pgd.col(..., comment=...)`; comments propagate to PostgreSQL DDL, Pydantic JSON Schema (`pgd.Create[T]` / `pgd.Patch[T]`), and `pgdorm[codegraph]`.
- **Row-Level Security:** Declare policies in `@classmethod def __policies__(cls) -> tuple[pgd.Policy, ...]`. Delegate child-table RLS cleanly to a parent table via `pgd.policy_of(Parent, cmd=pgd.enums.PolicyCmd.SELECT)`.
- **Single-Source Registry:** Collect tables, roles, and settings in `SCHEMA = pgd.Registry(...)`. Call `SCHEMA.describe()` for a compact semantic schema overview (`to_dict()` / `to_markdown()`).

```python
from datetime import datetime

import pgdorm as pgd
from pgdorm import Col


class Workspace(pgd.Table, schema="app", comment="Tenant root"):
    workspace_id: Col[int] = pgd.pk()
    slug: Col[str] = pgd.col(unique=True, comment="URL-safe identifier")


class Document(pgd.Table, schema="app"):
    document_id: Col[int] = pgd.pk()
    workspace_id: Col[int] = pgd.fk(Workspace, on_delete=pgd.enums.OnDelete.CASCADE)
    title: Col[str]
    updated_at: Col[datetime] = pgd.updated_at()


SCHEMA = pgd.Registry(Workspace, Document)
```

## What `pgdorm` Intentionally Does Not Do

- **No implicit lazy relationships:** Foreign keys never trigger hidden queries on attribute access; load related rows explicitly with `pgd.select(...).include(...).into(DTO)` or explicit joins.
- **No `defer=True` partial Table rows:** A hydrated `Table` instance always carries every declared column soundly. For wide tables, project columns explicitly with `.columns(...).into(SummaryDTO)`.
- **No untyped JSONB path DSL:** Prefer normalized relational columns and tables. When a genuinely schema-less payload is required, bind it to a typed model with `pgd.jsonb(PayloadModel)`.
- **No dynamic string table/column remapping:** Python attribute names map 1-to-1 to PostgreSQL `snake_case` identifiers.
