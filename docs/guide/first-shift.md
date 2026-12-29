# Quickstart

Sixty seconds from now you'll have PostgreSQL running locally, your first typed table queried over a 1-RTT pipeline, and a versioned migration project initialized with `pgdorm init`.

## Try It in 60 Seconds (Zero-Install Sandbox)

Want to see **1-RTT pipelining**, PostgreSQL 18 `RETURNING OLD/NEW`, a live caught **SQL branch coverage** miss flipping to 100%, and an `EXPLAIN` index proof before installing anything? Run the standalone script [`examples/try_pgdorm.py`](../../examples/try_pgdorm.py) directly with `uv` (starts a throwaway PostgreSQL 19 container via Docker automatically — `pgdorm` supports PostgreSQL 18+ — or reuses your existing `DATABASE_URL`):

```bash
uv run https://pgdorm.wergstatt.eu/try.py
```

Want a zero-lock-in read-only **PostgreSQL Hygiene Report** (unindexed foreign keys, tables missing primary keys, nullable `UNIQUE` traps, naive timestamps, unvalidated constraints) on any dev `DATABASE_URL` (or a throwaway demo database)?

```bash
uv run https://pgdorm.wergstatt.eu/audit.py
```

Prefer to inspect remote scripts before executing them? Download and review them first:

```bash
curl -fsSL https://pgdorm.wergstatt.eu/try.py -o try.py
less try.py && uv run try.py
```

## 60-Second Single-File Quickstart

**Requirements:** **Python 3.14+** (standard or free-threaded `3.15t`) and **PostgreSQL 18 or newer** (local install or Docker / OrbStack / Colima).

### 1. Install Python 3.14+ and `pgdorm` and start PostgreSQL

```bash
uv python install 3.14
uv init my-pgdorm-app --python 3.14 && cd my-pgdorm-app
uv add "pgdorm[binary]"  # bundles libpq; use plain `uv add pgdorm` with system libpq (including free-threaded 3.15t)

docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18-alpine
export DATABASE_URL="postgresql://postgres:dorm@localhost:5432/postgres"
```

### 2. Save `app.py` and run your first query

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#quickstart_app title="app.py" -->
```python title="app.py"
import asyncio
import os

import pgdorm as pgd


class Guest(pgd.Table, schema="public"):
    guest_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[str] = pgd.col(unique=True)
    first_name: pgd.Col[str]
    last_name: pgd.Col[str]
    full_name: pgd.Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pgd.Generated, ...]:
        return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)


SCHEMA = pgd.Registry(Guest)


async def main() -> None:
    async with await pgd.Pool.connect(os.environ["DATABASE_URL"]) as pool:
        await pool.create_all(SCHEMA)
        jumbo = await pool.one(
            pgd.insert(Guest)
            .values(Guest(email="jumbo@dorm.example", first_name="Jumbo", last_name="Kalahari"))
            .returning(Guest)
        )
        found = await pool.one(pgd.select(Guest).where(Guest.guest_id == jumbo.guest_id))
        print(f"Checked in #{found.guest_id}: {found.full_name} <{found.email}>")


if __name__ == "__main__":
    asyncio.run(main())
```
<!-- /dorm:test-code -->

```bash
uv run python app.py
# => Checked in #1: Jumbo Kalahari <jumbo@dorm.example>
```

This quickstart uses a trimmed `Guest` model where `pgd.pk()` creates a `BIGINT` identity key, `full_name` uses PostgreSQL 18's virtual generated column, and `SCHEMA = pgd.Registry(Guest)` acts as the single schema manifest shared by table creation, migrations, diagrams, and test fixtures. See the **[Dormitory Schema (Full Example)](../reference/dormitory-schema.md)** for the full 4-schema Elephant Dormitory model.

Live SQL branch coverage (`pytest --pgdorm-sql-cov`) ships right inside `pgdorm` — no separate package or extra is required. See **[SQL Branch Coverage](sql-branch-coverage.md)**.

Need the full column type table (`int → BIGINT`, `datetime → TIMESTAMPTZ`, `Range`, `IntEnum`, `CustomType`)? See **[Custom Types & PostgreSQL Type Markers](../reference/models-and-types.md#custom-types-postgresql-type-markers)**.

---

### 3. Initialize versioned migrations (`pgdorm init`)

Ready to evolve your schema with lock-safe, multi-schema migrations? The Typer-powered `pgdorm` CLI ships built in — scaffold a starter project in one command (or run via `uvx`):

```bash
uv run pgdorm init
```

See **[Migrations Quickstart](migrations-quickstart.md)** for the full `plan` → `migration upgrade` → `drift` loop, or **[House Rules & Error Fixes](house-rules-and-errors.md)** whenever a schema or join linter fires.

---

## Optional: Clone the Dormitory Repo to Run the Full Book

Want to run all 17 standalone story chapters (plus 8 migration chapters, field notes, and cookbook recipes — 50 runnable scripts in total) from **The Elephant Dormitory** locally?

### Requirements

- **Python 3.14+/3.15+** (minimum version declared in [`pyproject.toml`](../../pyproject.toml); pure-Python package supporting standard and free-threaded CPython)
- **PostgreSQL 18 or newer** (run `pgdorm doctor` to verify server compatibility; tests auto-discover a local PostgreSQL installation first, then fall back to Docker)
- **`uv`** (recommended Python package manager)
- **Optional extras:** `pgdorm[binary]` bundles `libpq` for `psycopg` (use plain `pgdorm` with system `libpq`, including on free-threaded `3.15t`); `pgdorm[testing]` adds snapshot and container helpers

### Clone and sync the workspace

```bash
git clone https://gitlab.com/wergstatt/pgdorm.git
cd pgdorm
uv sync --group dev --group docs
```

### Run Chapter 1 live (from your clone)

Every chapter in **The Elephant Dormitory** is a standalone Python file in [`examples/`](../../examples/README.md). Each script drops and recreates only its own `ex_<slug>` schema, so running it repeatedly is always clean:

<!-- dorm:run hello_dorm -->
```bash
uv run --no-sync python examples/hello_dorm.py
```
<!-- /dorm:run -->

You should see Jumbo Kalahari check in, get looked up, upgrade to `SILVER`, and check out — matching every highlighted `# =>` line in [Chapter 1](../story/01_hello_dorm.md).

### Verify the whole book

Want to run every standalone tutorial script against your local PostgreSQL and check every output and wire SQL snapshot? One advanced chapter needs a non-superuser role for Row-Level Security ([Chapter 14](../story/14_multitenancy_rls.md)). Normal `pgdorm` apps don't need it; create it once to run the full suite:

```bash
# Optional: only needed to run the RLS chapter (Ch. 14)
docker exec -i dorm-pg psql -U postgres -c "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;"

uv run --no-sync pytest tests/docs/test_examples.py -v
```

Want the narrative tour? Start **[The Elephant Dormitory](../story/00_prologue.md)**, or continue to **[Why pgdorm?](why-pgdorm.md)**.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
|  | [Why pgdorm? →](why-pgdorm.md) |
<!-- /dorm:nav -->
