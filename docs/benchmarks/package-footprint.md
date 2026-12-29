# Package & Wheel Footprint (7 Python ORMs)

How much code and how many transitive packages does each ORM pull into a clean PostgreSQL application environment?

> [!NOTE]
> **Accounting scope:** every ORM is measured as its **required PostgreSQL install** — the ORM, its PostgreSQL driver, and the required transitive closure from `uv.lock` (`pgdorm[binary]`, `sqlalchemy[asyncio]`, `psycopg[binary]` where needed). `pgdorm` itself ships as a single universal pure-Python `py3-none-any` wheel (compiler, migrations, SQL AST branch coverage, and testing toolkit included) built on three ecosystem pillars: `psycopg`, `pydantic`, and lazy-loaded `typer` CLIs.

## Compressed Wheel Download Size

![Compressed wheel download footprint across 7 Python ORMs](../assets/art/diagrams/bench-footprint-wheel.svg)

## Unpacked On-Disk Install Size

![Unpacked on-disk install footprint across 7 Python ORMs](../assets/art/diagrams/bench-footprint-unpacked.svg)

## Cold-Process Import Startup

How fast does each ORM load in a fresh Python interpreter (relevant for CLI tools, serverless workers, and short-lived test processes)? `pgdorm` defers SQL coverage, `doctor`, ERD rendering, `pydantic`, `pydantic_core`, `psycopg`, and `typer`/`rich` off the cold import path.

![Cold-process import startup across 7 Python ORMs](../assets/art/diagrams/bench-footprint-import.svg)

<!-- dorm:bench-footprint import -->
| ORM | Cold Import Statement | Median ms | Min ms | Retired Instructions |
| :--- | :--- | ---: | ---: | ---: |
| Django ORM `6.1.4` | `import django, psycopg` | **94.0 ms** | 93.7 ms | 782.9M |
| Oxyde `0.9.0` | `import oxyde` | **105.8 ms** | 103.5 ms | 842.7M |
| Iceaxe `0.18.0` | `import iceaxe` | **134.1 ms** | 132.7 ms | 1.06B |
| **pgdorm** `0.136.0` | `import pgdorm` | **153.0 ms** | 148.4 ms | 1.29B |
| SQLAlchemy 2 `2.1.10` | `import sqlalchemy, sqlalchemy.orm, sqlalchemy.ext.asyncio, asyncpg` | **173.7 ms** | 173.1 ms | 1.37B |
| SQLModel `0.0.50` | `import sqlmodel, asyncpg` | **226.0 ms** | 225.4 ms | 1.81B |
| SQLDataclass `0.4.3` | `import sqldataclass, asyncpg` | **244.8 ms** | 238.0 ms | 1.95B |
<!-- /dorm:bench-footprint -->

## Summary Comparison

<!-- dorm:bench-footprint summary -->
| ORM | PG Driver | ORM Wheel | Driver Wheel | Transitive Deps | **Total Wheel** | **Total Unpacked** | Packages |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 `2.1.10` | asyncpg | 2.37 MiB | 0.66 MiB | 0.33 MiB | **3.36 MiB** | 13.08 MiB | 4 |
| Iceaxe `0.18.0` | asyncpg | 0.52 MiB | 0.66 MiB | 4.27 MiB | **5.45 MiB** | 17.83 MiB | 12 |
| SQLModel `0.0.50` | asyncpg | 0.03 MiB | 0.66 MiB | 5.21 MiB | **5.90 MiB** | 19.84 MiB | 9 |
| SQLDataclass `0.4.3` | asyncpg | 0.06 MiB | 0.66 MiB | 5.21 MiB | **5.93 MiB** | 19.94 MiB | 9 |
| **pgdorm** `0.136.0` | psycopg[binary] | 0.86 MiB | 4.15 MiB | 4.28 MiB | **9.30 MiB** | 26.92 MiB | 15 |
| Oxyde `0.9.0` | oxyde-core (sqlx) | 0.14 MiB | 5.43 MiB | 4.37 MiB | **9.94 MiB** | 27.75 MiB | 15 |
| Django ORM `6.1.4` | psycopg[binary] | 8.05 MiB | 4.15 MiB | 0.08 MiB | **12.28 MiB** | 33.50 MiB | 5 |
<!-- /dorm:bench-footprint -->

### Key Observations

- **Compact universal pure-Python ORM wheel (`0.86 MiB`, zero platform-wheel matrix):** `pgdorm` itself is only `0.86 MiB` compressed (`3.26 MiB` unpacked) — containing the typed AST compiler, 1-RTT pipeline runtime, online migrations, SQL AST branch coverage, and testing toolkit in one universal `py3-none-any` wheel with zero custom Rust extension to compile or cross-build.
- **Fast cold-process import (`153.0 ms`, ahead of SQLAlchemy 2 + asyncpg):** Deferring `pydantic`, `pydantic_core`, `psycopg`, `typer`/`rich`, SQL branch coverage, `doctor`, and ERD rendering keeps `import pgdorm` at **`153.0 ms`** median (`1.29B` retired instructions) — faster than `SQLAlchemy 2 + asyncpg` (`173.7 ms`), `SQLModel` (`226.0 ms`), and `SQLDataclass` (`244.8 ms`).
- **Smaller than Rust-backed `Oxyde`, even with bundled `libpq` (`9.30 MiB` wheel):** Standing on `psycopg[binary]` (`4.15 MiB` including bundled `libpq`), `pydantic` / `pydantic-core` (`2.50 MiB`), and lazy-loaded `typer` / `rich` CLIs brings the full `pgdorm[binary]` closure to **`9.30 MiB` wheel (`26.92 MiB` unpacked, 15 packages)** — smaller than Rust-backed **Oxyde** (`9.94 MiB`, `27.75 MiB` unpacked, where the platform-specific `oxyde-core` Rust binary alone weighs `5.43 MiB` compressed / `13.80 MiB` unpacked) and **Django ORM** (`12.28 MiB`, `33.50 MiB` unpacked), while trailing slimmer driver-only stacks (**SQLAlchemy 2** at `3.36 MiB`, **Iceaxe** at `5.45 MiB`, **SQLModel** at `5.90 MiB`, **SQLDataclass** at `5.93 MiB`).
- **System `libpq` & shared-stack savings (`5.37 MiB` without `psycopg-binary`):** Installing plain `uv add pgdorm` against system `libpq` (the default on Linux/macOS containers with `libpq` installed and on free-threaded Python `3.15t`) drops the `3.93 MiB` `psycopg-binary` wheel (`9.76 MiB` unpacked) entirely to `5.37 MiB` compressed (`17.16 MiB` unpacked); and in FastAPI / Pydantic services, `pydantic` + `pydantic-core` (`2.50 MiB` wheel) are already present at zero marginal cost.

## Measurement Methodology

<!-- dorm:bench-footprint meta -->
- **Method:** Compressed wheel sizes come from `uv.lock` (matching active platform tags and PEP 508 markers) plus a freshly built pure-Python universal wheel (`uv build --wheel`) for `pgdorm`; unpacked sizes sum installed package files excluding `__pycache__`/`.pyc`.
- **Environment:** Darwin 25.6.0 (arm64) · Python `3.15.2` · wheel tag `cp315-cp315-macosx_26_0_arm64`
- **Snapshot:** `2026-12-29T23:57:22+00:00` · rev `tuoskrowvzoq/81c054154d7d`
<!-- /dorm:bench-footprint -->

```bash
# Reproduce from the repository root
uv run --no-sync python -m bench.footprint
uv run --no-sync python tools/docsgen sync
```

## Full Per-ORM Package Breakdown

<!-- dorm:bench-footprint packages -->
### SQLAlchemy 2 `2.1.10` (asyncpg) — 3.36 MiB wheel · 13.08 MiB unpacked · 4 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `sqlalchemy` | `2.1.10` | 2.37 MiB | 9.71 MiB |
| `driver` | `asyncpg` | `0.32.0` | 673.5 KiB | 2.20 MiB |
| `deps` | `greenlet` | `3.5.6` | 289.0 KiB | 1017.7 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |

### Iceaxe `0.18.0` (asyncpg) — 5.45 MiB wheel · 17.83 MiB unpacked · 12 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `iceaxe` | `0.18.0` | 534.3 KiB | 2.50 MiB |
| `driver` | `asyncpg` | `0.32.0` | 673.5 KiB | 2.20 MiB |
| `deps` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `deps` | `pygments` | `2.21.0` | 1.19 MiB | 4.41 MiB |
| `deps` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `deps` | `rich` | `15.0.0` | 303.4 KiB | 1.19 MiB |
| `deps` | `click` | `8.5.1` | 123.2 KiB | 439.5 KiB |
| `deps` | `markdown-it-py` | `4.3.0` | 94.7 KiB | 253.2 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `deps` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `deps` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |
| `deps` | `mdurl` | `0.1.2` | 9.7 KiB | 22.9 KiB |

### SQLModel `0.0.50` (asyncpg) — 5.90 MiB wheel · 19.84 MiB unpacked · 9 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `sqlmodel` | `0.0.50` | 30.7 KiB | 107.1 KiB |
| `driver` | `asyncpg` | `0.32.0` | 673.5 KiB | 2.20 MiB |
| `deps` | `sqlalchemy` | `2.1.10` | 2.37 MiB | 9.71 MiB |
| `deps` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `deps` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `deps` | `greenlet` | `3.5.6` | 289.0 KiB | 1017.7 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `deps` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `deps` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |

### SQLDataclass `0.4.3` (asyncpg) — 5.93 MiB wheel · 19.94 MiB unpacked · 9 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `sqldataclass` | `0.4.3` | 59.8 KiB | 207.0 KiB |
| `driver` | `asyncpg` | `0.32.0` | 673.5 KiB | 2.20 MiB |
| `deps` | `sqlalchemy` | `2.1.10` | 2.37 MiB | 9.71 MiB |
| `deps` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `deps` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `deps` | `greenlet` | `3.5.6` | 289.0 KiB | 1017.7 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `deps` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `deps` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |

### pgdorm `0.136.0` (psycopg[binary]) — 9.30 MiB wheel · 26.92 MiB unpacked · 15 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `pgdorm` | `0.136.0` | 882.7 KiB | 3.22 MiB |
| `driver` | `psycopg-binary` | `3.3.10` | 3.93 MiB | 9.76 MiB |
| `driver` | `psycopg` | `3.3.10` | 222.9 KiB | 779.6 KiB |
| `deps` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `deps` | `pygments` | `2.21.0` | 1.19 MiB | 4.41 MiB |
| `deps` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `deps` | `rich` | `15.0.0` | 303.4 KiB | 1.19 MiB |
| `deps` | `typer` | `0.29.5` | 121.3 KiB | 468.3 KiB |
| `deps` | `markdown-it-py` | `4.3.0` | 94.7 KiB | 253.2 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `deps` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `deps` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |
| `deps` | `mdurl` | `0.1.2` | 9.7 KiB | 22.9 KiB |
| `deps` | `shellingham` | `1.5.4` | 9.5 KiB | 18.2 KiB |
| `deps` | `annotated-doc` | `0.0.7` | 5.2 KiB | 9.4 KiB |

### Oxyde `0.9.0` (oxyde-core (sqlx)) — 9.94 MiB wheel · 27.75 MiB unpacked · 15 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `oxyde` | `0.9.0` | 143.1 KiB | 491.4 KiB |
| `driver` | `oxyde-core` | `0.8.0` | 5.43 MiB | 13.80 MiB |
| `deps` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `deps` | `pygments` | `2.21.0` | 1.19 MiB | 4.41 MiB |
| `deps` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `deps` | `rich` | `15.0.0` | 303.4 KiB | 1.19 MiB |
| `deps` | `typer` | `0.29.5` | 121.3 KiB | 468.3 KiB |
| `deps` | `markdown-it-py` | `4.3.0` | 94.7 KiB | 253.2 KiB |
| `deps` | `msgpack` | `1.2.4` | 89.1 KiB | 289.5 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `deps` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `deps` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |
| `deps` | `mdurl` | `0.1.2` | 9.7 KiB | 22.9 KiB |
| `deps` | `shellingham` | `1.5.4` | 9.5 KiB | 18.2 KiB |
| `deps` | `annotated-doc` | `0.0.7` | 5.2 KiB | 9.4 KiB |

### Django ORM `6.1.4` (psycopg[binary]) — 12.28 MiB wheel · 33.50 MiB unpacked · 5 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `django` | `6.1.4` | 8.05 MiB | 22.75 MiB |
| `driver` | `psycopg-binary` | `3.3.10` | 3.93 MiB | 9.76 MiB |
| `driver` | `psycopg` | `3.3.10` | 222.9 KiB | 779.6 KiB |
| `deps` | `sqlparse` | `0.6.1` | 50.0 KiB | 157.8 KiB |
| `deps` | `asgiref` | `3.14.0` | 28.1 KiB | 86.6 KiB |
<!-- /dorm:bench-footprint -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Trade-Offs & Design Choices](trade-offs.md) |  |
<!-- /dorm:nav -->
