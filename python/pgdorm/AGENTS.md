# python/pgdorm/AGENTS.md — Pure-Python ORM Core & Layer Contracts

This guide applies to all production code under `python/pgdorm/` and `python/_pgdorm_pytest/`.

## 9-Layer Import Spine (`pyproject.toml` `[tool.importlinter]`)

Dependencies flow strictly downward with zero import cycles and zero private cross-package imports (checked by `lint-imports` and `tests/architecture/test_layers.py`):

```
codegraph > testing > typing > migrate > runtime > query > model > enums > _compat
```

- **Nested sub-layer spines:**
  - `pgdorm.model`: `_schema > _rules > _fields > _expr`
  - `pgdorm.query`: `_internal > _compile > _ast > _clauses`
  - `pgdorm.runtime`: `_pool > _exec > _sql_cov > _primitives`
  - `pgdorm.migrate`: `__main__ > _cli > _exec > _plan > _catalog > enums`
  - `pgdorm.codegraph`: `__main__ > _cli > _query > _sync > _schema > _extract`
- **Facade & bridge rules:**
  - Internal modules are `_`-prefixed and never import their own or any enclosing package facade (`__init__.py`).
  - Only `pgdorm.testing` and `pgdorm.codegraph` import the root `pgdorm` facade; `pgdorm.testing` builds exclusively on `pgdorm` and `pgdorm.typing`.
  - `pgdorm.query._internal` is a protected bridge importable only by `pgdorm.runtime` and `pgdorm.migrate`.
  - **`no-typer-rich-outside-cli`**: `typer` and `rich` are imported strictly inside `pgdorm.migrate._cli` and `pgdorm.codegraph._cli` so library imports stay fast and clean.
  - `pgdorm.typing` exports pure static types, protocols, and aliases only (zero runtime helper functions). All facade `__all__` lists stay RUF022-sorted (`test_typing_invariants.py`).

## Three Ecosystem Pillars & Performance Contracts

- **`psycopg>=3.3.10` (`libpq` / optional `pgdorm[binary]` Cython `pq: binary`):**
  - Connections run with `autocommit=True` and execute batched/transactional work through `conn.pipeline()` in 1 RTT (lazy `BEGIN`, coalesced transaction-local `set_config(..., true)`, `COMMIT`, and `SAVEPOINT _pgdorm_cov` shadow probes fused under one `Sync`).
  - Native binary `COPY FROM STDIN (FORMAT binary)` (`pool.copy_in`) and `LISTEN`/`NOTIFY` run directly on `psycopg`; TLS, `SCRAM-SHA-256-PLUS`, `libpq 18+` `OAUTHBEARER` DSN keywords (`oauth_issuer`/`oauth_client_id`/`oauth_scope`), async `PoolConfig(password=...)` rotation, and startup timeouts (`statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`) delegate cleanly to `libpq`/`psycopg`.
  - Free-threaded `3.15t` runs pure `psycopg` against system `libpq` (avoid C-extension assumptions that break under `3.15t`).
- **`pydantic>=2.14.2` (`pydantic-core` JSON/DTO engine):**
  - `pgd.Table` instances remain lightweight, zero-`__dict__` `__slots__` objects hydrated via pre-bound slot setters (`_hydrate.py`) — never inherit `pgd.Table` from `BaseModel`.
  - `pgd.Create[T]` and `pgd.Patch[T]` accept both `pgd.UNSET` and `pydantic.MISSING` and expose `__get_pydantic_core_schema__`; `.into(BaseModel)` honors `validation_alias`, `AliasChoices`, and `by_name=True`; `pgd.jsonb()` validates typed `BaseModel`/`@dataclass`/discriminated `Union` payloads via cached `TypeAdapter`s.
- **`typer>=0.29.1` (lazy-loaded CLIs):**
  - Both `pgdorm` (`pgdorm.migrate._cli`) and `pgdorm-codegraph` (`pgdorm.codegraph._cli`) use `typer.Typer(add_completion=True)` with narrow `@*.command()` / `@*.callback()` exemptions from the 8-argument signature cap.

## Compiler, IR & Internal Schema Invariants

- **Metadata & AST traversal:**
  - Read table metadata through unified frozen **`TableInfo`** (`TableInfo.of(cls)` / `TableInfo.try_of(cls)` backed by `__pg_meta__`) and **`TableIrSpec`** — never probe `__pg_*` dunders with `getattr`.
  - Traverse and transform expressions via **`ExprNode.children()`**, **`ExprNode.map_children()`**, and O(1) type-keyed dispatch tables rather than long `isinstance` chains.
- **SQL compilation & zero raw SQL:**
  - Compose SQL in `pgdorm.query._compile` using `_sql_fmt.py` typed combinators (`Sql`, `Ident`, `QualIdent`, `SqlJoin`, `SqlLit`) and **PEP 750 `t"..."` templates** (`render_sql_template`, rejecting raw untagged interpolations, `0` `# noqa: S608`).
  - `pool.json()` / `pool.json_one()` default to **`JsonMode.SERVER`** (decorrelated materialized CTE + `json_agg(json_build_object(...))` directly in PostgreSQL), with `JsonMode.CLIENT` as an explicit opt-in.
  - Constant O(1) SQL shapes (`= ANY($1)`, `UNNEST(...) WITH ORDINALITY`), `ShapeHash`, and 6-stage SQL AST branch coverage probes live together in `pgdorm.query._compile`.
- **Shortcuts & ergonomics:**
  - `pgd.generated(lambda t: ...)` and `pgd.partition_key(strategy=...)` provide inline shorthands alongside `__generated__` and `PartitionBy`; `pool.insert(rows)` / `pgd.insert(rows)` handle both single rows and sequences; `pool.update(instance, patch)` and `pool.delete(instance)` enforce automatic `xmin` optimistic locking whenever `instance.xmin` is populated.
- **Internal schemas:** Migrations ledger owns **`_pgdm`**; CodeGraph owns **`_pgdc`**. Both are reserved and rejected for user tables (`SchemaLintError`).

## Python 3.14+/3.15+ & Four-Wall Typing Discipline

- **Zero `if TYPE_CHECKING:` blocks** and **zero `from __future__ import annotations`** (use PEP 649 deferred evaluation and clean downward layering).
- **Every internal `@dataclass`** must be `@dataclass(frozen=True, kw_only=True, slots=True)`.
- **No internal `TypedDict`** outside explicit external JSON boundaries (prefer frozen slotted dataclasses).
- **Four-Wall typing rules (`tools/repo_lint.py` + `tests/architecture/test_typing_invariants.py`):**
  - Every `typing.Any`, `typing.cast(...)`, and `# ty: ignore[rule]` in `python/pgdorm/` requires `# typing-boundary: <reason>`.
  - Never use `# type: ignore` or bare `# ty: ignore`. Run `ty check --error unused-ignore-comment` to keep `0` diagnostics.
  - Raising-only `__getattr__` must be annotated `(self, name: Never) -> Never` (`getattr-never-return`).
  - Keep `getattr_calls`, `typing_any`, `typing_casts` (floor `>= 12`), `ty_ignores`, and pure-AST `typing_public_objects` within `tools/archmap/budget.toml` caps, and maintain `100.00%` Python statement+branch coverage.
