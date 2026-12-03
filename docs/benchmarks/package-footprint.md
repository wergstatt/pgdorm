# Package & Wheel Footprint (8 ORMs)

How much code and how many transitive packages does each ORM pull into a clean PostgreSQL application environment?

> [!NOTE]
> **Honest accounting:** every ORM is plotted twice. **Base** is what a PostgreSQL app must install: the ORM, its PostgreSQL driver, and the required transitive closure from `uv.lock` (`sqlalchemy[asyncio]`, `psycopg[binary]` where needed). **Extended** adds the ORM's own opt-in *runtime* extras — `pgdorm[all]` (`arrow` + `pydantic`), `django[argon2,bcrypt]`, `tortoise-orm[accel]`, `piccolo[orjson,uvloop]` — but no drivers for other databases and no dev, docs, typing, or REPL extras. SQLAlchemy, SQLModel, SQLDataclass, and Peewee offer no such extras, so their two bars match. `pgdorm` bundles its compiled PostgreSQL wire protocol, TLS (`rustls`), SQL compiler, and migration engine inside one wheel (`0.00 MiB` external driver), so its *ORM* share is really *ORM + driver*.
>
> Extras that are only locked (never installed, so they cannot change the speed benchmarks) are sized from their wheel's contents.

## Compressed Wheel Download Size (Base vs Extended)

![Compressed wheel download footprint across 8 Python ORMs](../assets/art/diagrams/bench-footprint-wheel.svg)

## Unpacked On-Disk Install Size (Base vs Extended)

![Unpacked on-disk install footprint across 8 Python ORMs](../assets/art/diagrams/bench-footprint-unpacked.svg)

## Summary Comparison

<!-- dorm:bench-footprint summary -->
| ORM | PG Driver | ORM Wheel | Driver Wheel | Transitive Deps | **Total Wheel** | **Total Unpacked** | Packages | Optional Extras |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| Tortoise ORM `1.1.9` | asyncpg | 0.27 MiB | 0.66 MiB | 0.26 MiB | **1.19 MiB** | 4.37 MiB | 7 | +1.49 MiB [accel] |
| **pgdorm** `0.10.5` | built-in Rust wire | 1.95 MiB | 0.00 MiB | 0.00 MiB | **1.95 MiB** | 4.05 MiB | 1 | +38.16 MiB [all] |
| SQLAlchemy 2 `2.1.9` | asyncpg | 2.37 MiB | 0.66 MiB | 0.33 MiB | **3.35 MiB** | 13.06 MiB | 4 | — |
| Peewee `4.5.3` | psycopg[binary] | 0.19 MiB | 4.14 MiB | 0.00 MiB | **4.32 MiB** | 11.24 MiB | 3 | — |
| Piccolo ORM `1.39.0` | asyncpg | 0.42 MiB | 0.66 MiB | 3.85 MiB | **4.93 MiB** | 15.49 MiB | 23 | +1.47 MiB [orjson,uvloop] |
| SQLModel `0.0.50` | asyncpg | 0.03 MiB | 0.66 MiB | 5.21 MiB | **5.90 MiB** | 19.82 MiB | 9 | — |
| SQLDataclass `0.4.3` | psycopg[binary] | 0.06 MiB | 4.14 MiB | 4.93 MiB | **9.12 MiB** | 27.20 MiB | 9 | — |
| Django ORM `6.1.3` | psycopg[binary] | 8.03 MiB | 4.14 MiB | 0.08 MiB | **12.24 MiB** | 33.40 MiB | 5 | +0.49 MiB [argon2,bcrypt] |
<!-- /dorm:bench-footprint -->

### Key Observations

- **Smallest wheel download:** **Tortoise ORM + asyncpg** stays tiny (`1.19 MiB` wheel / `4.37 MiB` unpacked) because both Tortoise and `asyncpg` avoid `pydantic` and `libpq`.
- **Smallest on-disk install, driver included:** `pgdorm`'s base install is a single stripped wheel (`1.95 MiB`, `1` package) — PostgreSQL wire client, TLS, and compiler included. That is **42% smaller** than **SQLAlchemy 2 + asyncpg** (`3.35 MiB`), smaller than the bare SQLAlchemy wheel alone (`2.37 MiB`), and the **smallest unpacked footprint of all 8 ORMs** (`4.05 MiB` vs Tortoise's `4.37 MiB`).
- **The largest extended install is `pgdorm[all]`:** `40.11 MiB`, because `[arrow]` pulls in `pyarrow` (about `35.6 MiB` on its own) for zero-copy Arrow results; `[pydantic]` adds `2.56 MiB` more. Both are strictly opt-in — install only the extra you use. The peers' extras are small accelerators: Tortoise `[accel]` (`+1.49 MiB`), Piccolo `[orjson,uvloop]` (`+1.47 MiB`), Django `[argon2,bcrypt]` (`+0.49 MiB`).
- **Pydantic is opt-in:** applications that already use FastAPI or pydantic pay nothing extra for `pgdorm[pydantic]`; **SQLModel** and **SQLDataclass** carry the same packages as required dependencies.
- **Dependency-graph breadth:** **pgdorm** (`1` package), **Peewee** (`3`), **SQLAlchemy 2** (`4`), and **Django** (`5`) keep small, auditable base dependency trees, whereas **Piccolo ORM** pulls `23` transitive packages (`pydantic[email]`, `black`, `jinja2`, `dnspython`, `click`, ...).

## Measurement Methodology

<!-- dorm:bench-footprint meta -->
- **Method:** Compressed wheel sizes come from `uv.lock` (matching active platform tags and PEP 508 markers) plus a freshly built stripped release wheel (`maturin build --release --strip`) for `pgdorm`; unpacked sizes sum installed package files excluding `__pycache__`/`.pyc`.
- **Environment:** Darwin 25.6.0 (arm64) · Python `3.15.2` · wheel tag `cp315-cp315-macosx_26_0_arm64`
- **Snapshot:** `2026-12-03T13:05:56+00:00` · rev `lnynrmrotppu/1880f42a7b26`
<!-- /dorm:bench-footprint -->

```bash
# Reproduce from the repository root
uv run --no-sync python -m bench.footprint
uv run --no-sync python tools/docsgen sync
```

## Full Per-ORM Package Breakdown

<!-- dorm:bench-footprint packages -->
### Tortoise ORM `1.1.9` (asyncpg) — 1.19 MiB wheel · 4.37 MiB unpacked · 7 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `tortoise-orm` | `1.1.9` | 275.6 KiB | 1.04 MiB |
| `driver` | `asyncpg` | `0.32.0` | 673.5 KiB | 2.20 MiB |
| `deps` | `anyio` | `4.16.0` | 131.4 KiB | 540.2 KiB |
| `deps` | `idna` | `3.20` | 68.0 KiB | 334.6 KiB |
| `deps` | `pypika-tortoise` | `0.6.5` | 46.8 KiB | 199.0 KiB |
| `deps` | `aiosqlite` | `0.22.1` | 17.0 KiB | 54.7 KiB |
| `deps` | `iso8601` | `2.1.0` | 7.4 KiB | 20.8 KiB |
| `extras` | `uvloop` | `0.23.0` | 1.35 MiB | 4.21 MiB |
| `extras` | `orjson` | `3.13.0` | 120.6 KiB | 343.2 KiB |
| `extras` | `ciso8601` | `2.4.1` | 15.9 KiB | 78.7 KiB |

### pgdorm `0.10.5` (built-in Rust wire) — 1.95 MiB wheel · 4.05 MiB unpacked · 1 package

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `pgdorm` | `0.10.5` | 1.95 MiB | 4.05 MiB |
| `extras` | `pyarrow` | `26.0.1` | 35.60 MiB | 124.23 MiB |
| `extras` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `extras` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `extras` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `extras` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `extras` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |

### SQLAlchemy 2 `2.1.9` (asyncpg) — 3.35 MiB wheel · 13.06 MiB unpacked · 4 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `sqlalchemy` | `2.1.9` | 2.37 MiB | 9.69 MiB |
| `driver` | `asyncpg` | `0.32.0` | 673.5 KiB | 2.20 MiB |
| `deps` | `greenlet` | `3.5.6` | 289.0 KiB | 1017.7 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |

### Peewee `4.5.3` (psycopg[binary]) — 4.32 MiB wheel · 11.24 MiB unpacked · 3 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `peewee` | `4.5.3` | 190.0 KiB | 784.7 KiB |
| `driver` | `psycopg-binary` | `3.3.9` | 3.93 MiB | 9.75 MiB |
| `driver` | `psycopg` | `3.3.9` | 213.9 KiB | 739.0 KiB |

### Piccolo ORM `1.39.0` (asyncpg) — 4.93 MiB wheel · 15.49 MiB unpacked · 23 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `piccolo` | `1.39.0` | 431.3 KiB | 1.55 MiB |
| `driver` | `asyncpg` | `0.32.0` | 673.5 KiB | 2.20 MiB |
| `deps` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `deps` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `deps` | `dnspython` | `2.9.2` | 352.0 KiB | 1.13 MiB |
| `deps` | `black` | `26.10.1` | 233.7 KiB | 819.1 KiB |
| `deps` | `packaging` | `26.4` | 136.8 KiB | 521.3 KiB |
| `deps` | `jinja2` | `3.1.6` | 131.7 KiB | 485.4 KiB |
| `deps` | `click` | `8.5.1` | 123.2 KiB | 439.5 KiB |
| `deps` | `platformdirs` | `4.14.9` | 92.1 KiB | 669.9 KiB |
| `deps` | `idna` | `3.20` | 68.0 KiB | 334.6 KiB |
| `deps` | `pathspec` | `1.1.1` | 56.0 KiB | 160.9 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `deps` | `email-validator` | `2.3.0` | 34.8 KiB | 99.3 KiB |
| `deps` | `colorama` | `0.4.6` | 24.7 KiB | 76.0 KiB |
| `deps` | `docstring-parser` | `0.18.0` | 22.0 KiB | 71.9 KiB |
| `deps` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `deps` | `pytokens` | `0.4.1` | 13.4 KiB | 52.7 KiB |
| `deps` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |
| `deps` | `markupsafe` | `3.0.4` | 11.8 KiB | 72.3 KiB |
| `deps` | `inflection` | `0.5.1` | 9.2 KiB | 26.0 KiB |
| `deps` | `targ` | `0.7.0` | 7.2 KiB | 19.2 KiB |
| `deps` | `mypy-extensions` | `1.2.0` | 5.0 KiB | 11.5 KiB |
| `extras` | `uvloop` | `0.23.0` | 1.35 MiB | 4.21 MiB |
| `extras` | `orjson` | `3.13.0` | 120.6 KiB | 343.2 KiB |

### SQLModel `0.0.50` (asyncpg) — 5.90 MiB wheel · 19.82 MiB unpacked · 9 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `sqlmodel` | `0.0.50` | 30.7 KiB | 107.1 KiB |
| `driver` | `asyncpg` | `0.32.0` | 673.5 KiB | 2.20 MiB |
| `deps` | `sqlalchemy` | `2.1.9` | 2.37 MiB | 9.69 MiB |
| `deps` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `deps` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `deps` | `greenlet` | `3.5.6` | 289.0 KiB | 1017.7 KiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `deps` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `deps` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |

### SQLDataclass `0.4.3` (psycopg[binary]) — 9.12 MiB wheel · 27.20 MiB unpacked · 9 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `sqldataclass` | `0.4.3` | 59.8 KiB | 207.0 KiB |
| `driver` | `psycopg-binary` | `3.3.9` | 3.93 MiB | 9.75 MiB |
| `driver` | `psycopg` | `3.3.9` | 213.9 KiB | 739.0 KiB |
| `deps` | `sqlalchemy` | `2.1.9` | 2.37 MiB | 9.69 MiB |
| `deps` | `pydantic-core` | `2.50.5` | 2.02 MiB | 4.67 MiB |
| `deps` | `pydantic` | `2.14.4` | 483.3 KiB | 1.90 MiB |
| `deps` | `typing-extensions` | `4.16.0` | 44.5 KiB | 178.7 KiB |
| `deps` | `typing-inspection` | `0.4.5` | 14.5 KiB | 54.2 KiB |
| `deps` | `annotated-types` | `0.8.0` | 13.1 KiB | 35.7 KiB |

### Django ORM `6.1.3` (psycopg[binary]) — 12.24 MiB wheel · 33.40 MiB unpacked · 5 packages

| Role | Package | Version | Wheel | Unpacked |
| :--- | :--- | :--- | ---: | ---: |
| `orm` | `django` | `6.1.3` | 8.03 MiB | 22.69 MiB |
| `driver` | `psycopg-binary` | `3.3.9` | 3.93 MiB | 9.75 MiB |
| `driver` | `psycopg` | `3.3.9` | 213.9 KiB | 739.0 KiB |
| `deps` | `sqlparse` | `0.6.1` | 50.0 KiB | 157.8 KiB |
| `deps` | `asgiref` | `3.13.0` | 26.9 KiB | 82.6 KiB |
| `extras` | `bcrypt` | `5.1.0` | 218.4 KiB | 552.8 KiB |
| `extras` | `cffi` | `2.1.1` | 180.7 KiB | 601.8 KiB |
| `extras` | `pycparser` | `3.12` | 61.1 KiB | 256.1 KiB |
| `extras` | `argon2-cffi-bindings` | `26.2.0` | 23.7 KiB | 78.9 KiB |
| `extras` | `argon2-cffi` | `25.1.0` | 14.3 KiB | 34.0 KiB |
<!-- /dorm:bench-footprint -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← External ORM Suite (A–K)](orm-benchmarks.md) | [Proving Grounds →](../proving/index.md) |
<!-- /dorm:nav -->
