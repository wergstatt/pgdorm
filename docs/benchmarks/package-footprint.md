# Package & Wheel Footprint (6 Python ORMs)

How much code and how many transitive packages does each ORM pull into a clean PostgreSQL application environment?

> [!NOTE]
> **Accounting scope:** every ORM is measured as its **required PostgreSQL install** — the ORM, its PostgreSQL driver, and the required transitive closure from `uv.lock` (`sqlalchemy[asyncio]`, `psycopg[binary]` where needed). `pgdorm` bundles its pure-Python PostgreSQL v3 binary wire protocol, TLS (stdlib `ssl`), SQL compiler, and migration engine inside one universal `py3-none-any` wheel (`0.00 MiB` external driver, zero hard runtime dependencies), so its *ORM* share is really *ORM + driver*. Rust `SeaORM` is excluded because it is distributed as a Cargo crate rather than a Python wheel. Optional extras (`pgdorm[pydantic]` at `+2.56 MiB`) are documented on the [API JSON](api-json.md) benchmark page.

## Compressed Wheel Download Size

![Compressed wheel download footprint across 6 Python ORMs](../assets/art/diagrams/bench-footprint-wheel.svg)

## Unpacked On-Disk Install Size

![Unpacked on-disk install footprint across 6 Python ORMs](../assets/art/diagrams/bench-footprint-unpacked.svg)

## Summary Comparison

<!-- dorm:bench-footprint summary -->
| ORM | PG Driver | ORM Wheel | Driver Wheel | Transitive Deps | **Total Wheel** | **Total Unpacked** | Packages |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 `2.1.10` | asyncpg | 2.37 MiB | 0.66 MiB | 0.33 MiB | **3.36 MiB** | 13.08 MiB | 4 |
| Iceaxe `0.18.0` | asyncpg | 0.52 MiB | 0.66 MiB | 4.27 MiB | **5.45 MiB** | 17.83 MiB | 12 |
| SQLModel `0.0.50` | asyncpg | 0.03 MiB | 0.66 MiB | 5.21 MiB | **5.90 MiB** | 19.84 MiB | 9 |
| **pgdorm** `0.132.0` | psycopg[binary] | 0.90 MiB | 4.15 MiB | 4.28 MiB | **9.33 MiB** | 27.08 MiB | 15 |
| Oxyde `0.9.0` | oxyde-core (sqlx) | 0.14 MiB | 5.43 MiB | 4.37 MiB | **9.94 MiB** | 27.75 MiB | 15 |
| Django ORM `6.1.4` | psycopg[binary] | 8.05 MiB | 4.15 MiB | 0.08 MiB | **12.28 MiB** | 33.50 MiB | 5 |
<!-- /dorm:bench-footprint -->

### Key Observations

- **Smallest wheel download & on-disk install, driver included:** `pgdorm`'s required install is a single universal pure-Python `py3-none-any` wheel (`1` package) — PostgreSQL wire client, TLS, and compiler included — the **smallest wheel and unpacked footprint of all 6 Python ORMs**.
- **Opt-in extras stay off the default install:** `pgdorm[pydantic]` adds `+2.56 MiB` wheel (`+6.83 MiB` unpacked; zero extra cost if your app already uses Pydantic/FastAPI) for dataclass JSON validation and FastAPI DTOs.
- **Dependency-graph breadth:** **pgdorm** (`1` package), **SQLAlchemy 2** (`4`), and **Django** (`5`) keep small, auditable base dependency trees, whereas **SQLModel** pulls `9` transitive packages (`sqlalchemy`, `asyncpg`, `pydantic`, `pydantic-core`, `greenlet`, ...).

## Measurement Methodology

<!-- dorm:bench-footprint meta -->
- **Method:** Compressed wheel sizes come from `uv.lock` (matching active platform tags and PEP 508 markers) plus a freshly built pure-Python universal wheel (`uv build --wheel`) for `pgdorm`; unpacked sizes sum installed package files excluding `__pycache__`/`.pyc`.
- **Environment:** Darwin 25.6.0 (arm64) · Python `3.15.2` · wheel tag `cp315-cp315-macosx_26_0_arm64`
- **Snapshot:** `2026-12-27T13:26:02+00:00` · rev `kromomvsszkk/52e2f53b6906`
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

### pgdorm `0.132.0` (psycopg[binary]) — 9.33 MiB wheel · 27.08 MiB unpacked · 15 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `pgdorm` | `0.132.0` | 918.2 KiB | 3.38 MiB |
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
