# pgdorm

**The PostgreSQL 18 ORM for Python that never takes a night off.**

`pgdorm` is a 100%-PostgreSQL (18+) typed Python 3.15+ ORM backed by a Rust schema IR, SQL compiler, and Tokio binary wire client (PyO3 `abi3t-py315`, supporting both GIL and free-threaded Python). Zero raw SQL escape hatches, 1-RTT pipelines, O(1) `pg_stat_statements` shapes, and zero-copy Apache Arrow integration.

- **Read the illustrated book:** [The Elephant Dormitory](https://wergstatt.gitlab.io/pgdorm/) (or browse [`docs/index.md`](docs/index.md) right here in the repo)
- **Explore the opinionated benchmarks:** [`bench/README.md`](bench/README.md) (7 Python ORMs × 7 PostgreSQL 18 workloads, wire RTTs & CPU instruction counters)
- **Run the 20 standalone examples:** [`examples/README.md`](examples/README.md)
- **How every code block & SQL transcript stays verified:** [`docs/backstage/index.md`](docs/backstage/index.md)

<!-- dorm:stats -->
**20** runnable programs · **116** outputs verified on every test run · **941** SQL statements captured live from PostgreSQL 18
<!-- /dorm:stats -->

## Installation

Requires **Python 3.15+** (standard or free-threaded `3.15t`) and **PostgreSQL 18+**.

```bash
uv add pgdorm
# or
pip install pgdorm
```

Optional extras: `pgdorm[arrow]`, `pgdorm[otel]`, `pgdorm[testing]`.

## 30-second taste

Insert a row and receive its identity primary key, PostgreSQL 18 `uuidv7()`, column defaults, and virtual generated `full_name` in **1 round trip**:

<!-- dorm:code hello_dorm#check_in -->
```python title="examples/097_hello_dorm.py · check_in" hl_lines="16"
async def check_in(pool: pg.Pool) -> Guest:
    jumbo = await pool.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species=Species.SAVANNA,
                country="BW",
            )
        )
        .returning(Guest)
    )
    print(f"checked in {jumbo.full_name} [{jumbo.species.name}] tier={jumbo.loyalty_tier.name}")
    # => checked in Jumbo Kalahari [SAVANNA] tier=CALF
    return jumbo
```
<!-- /dorm:code -->

## Why `pgdorm`?

- **1-RTT & O(1) `pg_stat_statements`:** `= ANY($1)` instead of variable-length `IN (...)`, `UNNEST WITH ORDINALITY` bulk inserts, lazy `BEGIN`, `tx.pipeline(commit=True)` with `pg.currval()`, and 2-RTT `pool.split_load()`.
- **PostgreSQL 18 on day one:** `RETURNING OLD/NEW`, `PRIMARY KEY (… WITHOUT OVERLAPS)` temporal keys, `MERGE … RETURNING`, `uuidv7()`, `VIRTUAL` generated columns, and `COPY (ON_ERROR ignore)`.
- **Strict, typed & zero raw SQL:** `pg.Table` models are slot-backed (`__slots__`), `ty` and `mypy --strict` clean, with `TypeTable` lookups, `pg.UNSET` PATCH semantics, FastAPI `pg.Create[T]` / `pg.Patch[T]`, `JoinLintError`, and `UnsafeDmlError`.
- **Production-ready plumbing:** PgBouncer transaction-pooling hygiene (`local_settings=` via `set_config(..., true)`, `ON COMMIT DROP` staging), online lock-friendly migrations (`pgdorm.migrate`), and zero-copy Arrow relays to Polars and DuckDB.

## Quickstart

```bash
docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18
export DATABASE_URL="postgresql://postgres:dorm@localhost:5432/postgres"
uv sync --group dev --group docs
uv run --no-sync maturin develop
uv run --no-sync python examples/097_hello_dorm.py
```

## Development & checks

```bash
# Run the test suite (PostgreSQL 18 + docs/examples verification)
uv run --no-sync pytest --check-readmes

# Sync book regions, nav, avatars, and example LOC prefixes
uv run --no-sync python examples/_tools.py sync-names

# Verify docs & build the site strictly
uv run --no-sync python tools/docsgen check
uv run --no-sync --group docs mkdocs build --strict
```

## Contributing, Security & License

- [Contributing Guide](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Security Policy](SECURITY.md)
- MIT License — see [LICENSE](LICENSE).
