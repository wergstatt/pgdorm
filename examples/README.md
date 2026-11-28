# `pgdorm` Examples — The Elephant Dormitory

Every numbered file in this folder is a standalone, runnable PostgreSQL 18 program prefixed with its **exact zero-padded line count (`<NNN>_<slug>.py`)** so the directory reads naturally from trivial CRUD up to partitioned Arrow/Polars pipelines.

All examples share one canonical schema in [schema.py](./schema.py) and are woven into an illustrated narrative tutorial in [docs/story/](../docs/story/00_prologue.md).

## Quickstart

```bash
docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18
export DATABASE_URL=postgresql://postgres:dorm@localhost:5432/postgres
uv run --no-sync python examples/083_hello_dorm.py
```

Each script drops and recreates only its own `ex_<slug>` schema and includes inline `# =>` output expectations checked live against PostgreSQL 18 by [tests/test_examples.py](../tests/test_examples.py).

## Complexity Index

| Lines | Script | Story Chapter | Summary |
| :---: | :--- | :--- | :--- |
| `083` | [`083_hello_dorm.py`](./083_hello_dorm.py) | [Act I · Ch. 1 — First Night Shift (CRUD)](../docs/story/01_hello_dorm.md) | Open The Elephant Dormitory and run basic create, read, update, and delete queries. |
| `148` | [`148_bulk_insert_and_upsert.py`](./148_bulk_insert_and_upsert.py) | [Act I · Ch. 3 — Outfitting 20 Rooms & Herd Upserts](../docs/story/03_bulk_insert_and_upsert.md) | Bulk UNNEST inserts, O(1) = ANY($1) lookups, and ON CONFLICT DO UPDATE herd syncing. |
| `156` | [`156_arrow_polars_analytics.py`](./156_arrow_polars_analytics.py) | [Act IV · Ch. 16 — Trunk-Keycard Streams with Arrow & Polars](../docs/story/16_arrow_polars_analytics.md) | Partitioned keycard door events streamed zero-copy between PG 18 and Polars via Arrow. |
| `158` | [`158_column_types_and_ddl.py`](./158_column_types_and_ddl.py) | [Act I · Ch. 4 — Species, UUIDv7, Virtual Columns & JSONB](../docs/story/04_column_types_and_ddl.md) | TypeTables, TypeDecorator, UUIDv7, virtual columns, typed Jsonb[T], arrays & partial indexes. |
| `160` | [`160_patch_and_returning.py`](./160_patch_and_returning.py) | [Act I · Ch. 2 — PATCH, RETURNING OLD/NEW & Guardrails](../docs/story/02_patch_and_returning.md) | Tri-state UNSET patches, PG 18 RETURNING OLD/NEW, unsafe-DML guard, and typed constraint errors. |

> Keep line-count prefixes and this index synced after edits with `uv run --no-sync python examples/_tools.py sync-names`.
