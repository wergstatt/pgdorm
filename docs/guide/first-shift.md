# Before Your First Shift

Never run PostgreSQL or `pgdorm` on your machine before? Ten minutes from now you'll have a live PostgreSQL container humming on localhost and your first elephant checked in.

## What you need

- **Python** (minimum version declared in [`pyproject.toml`](../../pyproject.toml); ships free-threaded `abi3t` wheels)
- **PostgreSQL** (run `pgdorm doctor` to verify server compatibility — easiest via Docker, OrbStack, or Colima, or a local Homebrew/native install)
- **`uv`** (recommended Python package manager) or `pip`
- **Rust toolchain** (`rustup` / `cargo`, minimum edition in [`Cargo.toml`](../../Cargo.toml)) — only if you clone this repository to build from source and run the book's `examples/`

## 1. Start PostgreSQL

Spin up a disposable PostgreSQL instance in Docker:

```bash
docker run -d \
  --name dorm-pg \
  -e POSTGRES_PASSWORD=dorm \
  -p 5432:5432 \
  postgres:18
```

Enable `btree_gist` once (required by PostgreSQL for `PRIMARY KEY (room_id, stay WITHOUT OVERLAPS)` in Chapters 5–8 and 10–11) and create the non-superuser role used by Chapter 14's Row-Level Security demo:

```bash
docker exec -i dorm-pg psql -U postgres \
  -c "CREATE EXTENSION IF NOT EXISTS btree_gist;" \
  -c "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;"
```

Point `DATABASE_URL` at it:

```bash
export DATABASE_URL="postgresql://postgres:dorm@localhost:5432/postgres"
```

## 2. Install `pgdorm`

### Path A — Use `pgdorm` in your own project

```bash
uv add pgdorm
# or
pip install pgdorm
```

Optional extras: `pgdorm[arrow]`, `pgdorm[otel]`, `pgdorm[testing]`.

### Path B — Clone this repository to run the book's examples

The 20 standalone chapter scripts live in this repository's [`examples/`](../../examples/README.md) folder. Clone the repo and compile the Rust extension once:

```bash
git clone https://gitlab.com/wergstatt/pgdorm.git
cd pgdorm
uv sync --group dev --group docs
uv run --no-sync maturin develop
```

## 3. Run Chapter 1 live (from your clone)

Every chapter in **The Elephant Dormitory** is a standalone Python file in [`examples/`](../../examples/README.md). Each script drops and recreates only its own `ex_<slug>` schema, so running it repeatedly is always clean:

<!-- dorm:run hello_dorm -->
```bash
uv run --no-sync python examples/097_hello_dorm.py
```
<!-- /dorm:run -->

You should see Jumbo Kalahari check in, get looked up, upgrade to `SILVER`, and check out — matching every highlighted `# =>` line in [Chapter 1](../story/01_hello_dorm.md).

## 4. Verify the whole book

Want to run all 20 chapters against PostgreSQL and check every output and wire SQL snapshot?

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
