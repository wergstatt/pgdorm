# Before Your First Shift

Never run PostgreSQL 18 or `pgdorm` on your machine before? Ten minutes from now you'll have a live PostgreSQL 18 container humming on localhost and your first elephant checked in.

## What you need

- **Python 3.15+** (pgdorm targets Python 3.15+ with free-threaded `abi3t` wheels, native `lazy import`, `TypeForm`, and `frozendict`)
- **PostgreSQL 18+** (easiest via Docker, OrbStack, or Colima — or a local Homebrew/native install)
- **`uv`** (recommended Python package manager) or `pip`

## 1. Start PostgreSQL 18

Spin up a disposable PostgreSQL 18 instance in Docker:

```bash
docker run -d \
  --name dorm-pg \
  -e POSTGRES_PASSWORD=dorm \
  -p 5432:5432 \
  postgres:18
```

Point `DATABASE_URL` at it:

```bash
export DATABASE_URL="postgresql://postgres:dorm@localhost:5432/postgres"
```

> [!TIP]
> **💡 Chapter 14 (Row-Level Security) note**
>
> Chapter 14 uses a non-superuser role (`pgdorm_rls_user`) so PostgreSQL enforces RLS policies instead of bypassing them. Create it once if you want to run Chapter 14 standalone:
>
> ```bash
> docker exec -it dorm-pg psql -U postgres -c "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;"
> ```

## 2. Install `pgdorm`

In your own project:

```bash
uv add pgdorm
```

Or if you cloned this repository to run the book's examples directly (requires a Rust toolchain for the native PyO3 extension):

```bash
uv sync --group dev --group docs
uv run --no-sync maturin develop
```

## 3. Run Chapter 1 live

Every chapter in **The Elephant Dormitory** is a standalone Python file in [`examples/`](../../examples/README.md). Each script drops and recreates only its own `ex_<slug>` schema, so running it repeatedly is always clean:

```bash
uv run --no-sync python examples/097_hello_dorm.py
```

You should see Jumbo Kalahari check in, get looked up, upgrade to `SILVER`, and check out — matching every highlighted `# =>` line in [Chapter 1](../story/01_hello_dorm.md).

## 4. Verify the whole book

Want to run all 20 chapters against PostgreSQL 18 and check every output and wire SQL snapshot?

```bash
uv run --no-sync pytest tests/docs/test_examples.py -v
```

Ready? It's Friday, 23:45 in Lisbon, and a woolly mammoth just crashed the spreadsheet.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Welcome](../index.md) | [Coming From Another ORM? →](coming-from-other-orms.md) |
<!-- /dorm:nav -->
