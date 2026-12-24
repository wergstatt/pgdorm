---
name: pgdorm-queries
description: Build typed, constant-shape PostgreSQL 18+ SELECT, JOIN, CTE, DML, FTS, and array queries with pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Queries, Expressions & Typed DML

Every query compiles through the Rust AST compiler into deterministic, O(1)-shape parameterized SQL.

## Core Idioms

- **Constant-Shape Membership:** Use `Col.in_any(values)` (`= ANY($1)`) instead of variable-length `IN ($1, $2, ...)` lists so PostgreSQL prepared statement caches stay bounded.
- **Joins & Quantifiers:** Use `.join()`, `.left_join()`, `.semi_join()`, `.anti_join()`, `.every_join()` (NULL-safe universal quantifier), and `.asof_join()`.
- **Eager Nesting into DTOs:** Combine `.include(Child)` with `.into(ParentDTO)` to hydrate nested graphs in a single round trip without N+1 queries.
- **Set Operations:** Chain `.union()`, `.union_all()`, `.intersect()`, `.intersect_all()`, `.except_()`, and `.except_all()` directly on `pgd.select(...)` (or call `pgd.union_all(...)`, `pgd.intersect_all(...)`, `pgd.except_all(...)`).
- **Bulk Constant-Shape DML:** Use `pgd.insert()`, `pgd.update()`, `pgd.update_many(Table, rows, fields=..., key=...)` (`UPDATE ... FROM UNNEST`), `pgd.delete()`, and `pgd.merge()` (`MERGE INTO ... RETURNING`).
- **PEP 750 t-strings:** Build safe parameterized string expressions with `pgd.concat_template(t"...")`, `Col.like_template(t"...")`, and `Col.ilike_template(t"...")`.
- **Full-Text Search & Arrays:** Combine weighted vectors with `pgd.setweight(expr, pgd.enums.LexemeWeight.A)` and `pgd.tsvector_concat(...)`. Mutate PostgreSQL arrays atomically via `.array_append()`, `.array_prepend()`, `.array_cat()`, `.array_remove()`, and `.array_replace()`.

```python
import pgdorm as pgd

q = (
    pgd.select(Document)
    .where(Document.workspace_id.in_any(workspace_ids))
    .where(Document.title.ilike_template(t"%{needle}%"))
    .order_by(Document.document_id.desc())
    .limit(25)
)
```

## What `pgdorm` Intentionally Does Not Do

- **Zero raw SQL:** Public raw SQL escapes (`execute_raw`, `query_raw`, `pgd.raw`, `text(...)`) do not exist. Express PostgreSQL constructs through typed AST primitives (`pgd.func(...)`, `pgd.cast(...)`, `pgd.select_expr(...)`, `pgd.case(...)`, `pgd.cte(...)`).
- **No dynamic `IN (...)` list expansion:** Always pass collections to `.in_any(seq)` or `pgd.unnest(...)`.
- **No implicit `SELECT *` mutations without predicates:** Unfiltered `pgd.update(T)` / `pgd.delete(T)` require explicit `.where(...)` or `.all_rows(reason=...)`.
- **No client-side query concatenation wrapper:** Use explicit CTEs plus `.union_all()` and window functions (`pgd.row_number()`) when combining heterogeneous result streams.
