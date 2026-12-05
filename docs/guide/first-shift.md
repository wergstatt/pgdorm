# Before Your First Shift

Never run PostgreSQL or `pgdorm` on your machine before? Sixty seconds from now you'll have a live PostgreSQL container humming on localhost and your first typed query running — no repo clone required.

## 60-Second Single-File Quickstart

**Requirements:** **Python 3.15+** (`abi3t` free-threaded wheels) and **PostgreSQL 18 or newer** (Docker, OrbStack, Colima, or local install).

### 1. Install Python 3.15 + `pgdorm` and start PostgreSQL

```bash
uv python install 3.15
uv init my-pgdorm-app --python 3.15 && cd my-pgdorm-app
uv add pgdorm  # extras: [pydantic] validation (FastAPI, dataclass JSON), [arrow] Arrow results, [all] both

docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18-alpine
export DATABASE_URL="postgresql://postgres:dorm@localhost:5432/postgres"
```

### 2. Save `app.py` and run your first query

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#quickstart_app title="app.py" -->
```python title="app.py"
import asyncio
import os

import pgdorm as pg


class Guest(pg.Table, schema="public"):
    guest_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(unique=True)
    first_name: pg.Col[str]
    last_name: pg.Col[str]
    full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)


async def main() -> None:
    async with await pg.Pool.connect(os.environ["DATABASE_URL"]) as pool:
        await pool.create_all(Guest)
        jumbo = await pool.one(
            pg.insert(Guest)
            .values(Guest(email="jumbo@dorm.example", first_name="Jumbo", last_name="Kalahari"))
            .returning(Guest)
        )
        found = await pool.one(pg.select(Guest).where(Guest.guest_id == jumbo.guest_id))
        print(f"Checked in #{found.guest_id}: {found.full_name} <{found.email}>")


if __name__ == "__main__":
    asyncio.run(main())
```
<!-- /dorm:test-code -->

```bash
uv run python app.py
# => Checked in #1: Jumbo Kalahari <jumbo@dorm.example>
```

This quickstart uses a trimmed `Guest` model with PostgreSQL 18's virtual generated `full_name`; see the **[Schema Reference](../story/schema_reference.md)** for the full Elephant Dormitory schema.

Need the full column type table (`int → BIGINT`, `datetime → TIMESTAMPTZ`, `Range`, `Jsonb`, `IntEnum`, `CustomType`)? See the **[Python → PostgreSQL Type Map](../reference/models-and-types.md#python-to-postgresql-type-map)**.

---

## The 5 House Rules

`pgdorm` enforces strict PostgreSQL guardrails at class-definition and query-build time:

1. **Singular `snake_case` & PG 18 keyword hygiene**: `class OrderItem(pg.Table)` maps to `order_item` (unquoted). Explicit `name="..."` overrides and PostgreSQL 18 reserved/type/column keywords (`order`, `user`, `group`, `window`, etc.) raise `SchemaLintError`.
2. **Own-PK `<table_name>_id` & strict FK naming**: Every permanent table declares `<table_name>_id` (`guest_id`, not `id`), every FK column is named `<ref_col>` or `<role>_<ref_col>` with an explicit `on_delete=...`, and nullable `UNIQUE` constraints/indexes require `nulls=pg.enums.UniqueNulls.DISTINCT | NOT_DISTINCT`.
3. **`TypeTable` classes subclass `IntEnum` and end in `Type`**: Use `class RoomStatusType(pg.TypeTable): AVAILABLE = 1; OCCUPIED = 2` (immutable 2-column lookup table with `ON DELETE RESTRICT` auto-FKs). Declaring `Col[<StrEnum>]` or string discriminators raises `SchemaLintError`.
4. **Zero raw SQL execution**: Never call `pool.execute("SELECT ...")` or `pg.raw(...)` — they do not exist. Compose everything with `pg.select`, `pg.insert`, `pg.update`, `pg.delete`, `pg.func`, `pg.cast`, and `pg.lit`.
5. **Explicit, indexed joins & `= ANY($1)`**: `JoinLintError` blocks ambiguous or unindexed foreign-key joins (opt out explicitly with `.allow_seq_scan(reason="...")`), and membership filters use `Col.in_any(values)` so PostgreSQL caches one prepared statement forever.

Hit a linter or runtime error? Jump to **[House Rules & Error Fixes](house-rules-and-errors.md)** or look up any signature in the **[API Reference](../reference/index.md)**.

---

## Optional: Clone the Dormitory Repo to Run the 20-Chapter Book

Want to run all 20 standalone tutorial chapters from **The Elephant Dormitory** locally?

### Requirements

- **Python 3.15+** (minimum version declared in [`pyproject.toml`](../../pyproject.toml); ships free-threaded `abi3t` wheels)
- **PostgreSQL 18 or newer** (run `pgdorm doctor` to verify server compatibility)
- **`uv`** (recommended Python package manager)
- **Rust toolchain** (`rustup` / `cargo`, minimum edition in [`Cargo.toml`](../../Cargo.toml)) — only needed when building from source inside a repo clone

### Clone and build the Rust extension

```bash
git clone https://gitlab.com/wergstatt/pgdorm.git
cd pgdorm
uv sync --group dev --group docs
uv run --no-sync maturin develop
```

### Run Chapter 1 live (from your clone)

Every chapter in **The Elephant Dormitory** is a standalone Python file in [`examples/`](../../examples/README.md). Each script drops and recreates only its own `ex_<slug>` schema, so running it repeatedly is always clean:

<!-- dorm:run hello_dorm -->
```bash
uv run --no-sync python examples/101_hello_dorm.py
```
<!-- /dorm:run -->

You should see Jumbo Kalahari check in, get looked up, upgrade to `SILVER`, and check out — matching every highlighted `# =>` line in [Chapter 1](../story/01_hello_dorm.md).

### Verify the whole book

Want to run all 20 tutorial chapters against your local PostgreSQL and check every output and wire SQL snapshot? One advanced chapter needs a non-superuser role for Row-Level Security ([Chapter 14](../story/14_multitenancy_rls.md)). Normal `pgdorm` apps don't need it; create it once to run the full suite:

```bash
# Optional: only needed to run the RLS chapter (Ch. 14)
docker exec -i dorm-pg psql -U postgres -c "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;"

uv run --no-sync pytest tests/docs/test_examples.py -v
```

Ready? It's Friday, 23:45 in Lisbon, and a woolly mammoth just crashed the spreadsheet.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Why pgdorm? (10-Minute Evaluation)](why-pgdorm.md) | [Migrations Quickstart →](migrations-quickstart.md) |
<!-- /dorm:nav -->
