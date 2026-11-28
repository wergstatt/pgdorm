# Full Elephant Dormitory Schema Reference

Every example in `examples/` draws from a single canonical model in `examples/schema.py` — no duplicated table boilerplate, no diverging column definitions across chapters.

## Complete Entity-Relationship Diagram

Generated directly from `examples/schema.py` via `pg.to_svg_erd(*ALL_TABLES)`:

{{erd: full}}

## The 5-Act Roadmap

| Act | Theme | Core `pgdorm` Features | Status |
| :--- | :--- | :--- | :---: |
| **Act I** | First Night Shift | CRUD, `UNSET` PATCH, `RETURNING OLD/NEW`, `UNNEST` bulk insert, `= ANY($1)`, `ON CONFLICT`, `TypeTable`, `TypeDecorator`, UUIDv7, virtual columns, `Jsonb[T]`, partial indexes | **Live** |
| **Act II** | Full House Chaos | Auto `JOIN ... USING`, `JoinLintError`, `Select.split`, PG 18 `WITHOUT OVERLAPS` temporal keys, STI (`Payment`) & CTI (`Task`), `SKIP LOCKED` + `LISTEN/NOTIFY` | Planned |
| **Act III** | Scaling the Desk | Keyset pagination (`tuple_`), 1-RTT `pipeline()`, `pg.prepare()` (E7), `pool.stream()` (E6), `ReadPool`, `ROLLUP`/windows, `recursive_cte` | Planned |
| **Act IV** | Herd Scale & Data | `pg_temp` staging + `MERGE`, multi-dorm RLS (`local_settings`, PgBouncer-safe), range partitioning, **Arrow & Polars** | **Ch. 16 Live** |
| **Act V** | Production Ops | FastAPI `Create[T]`/`Patch[T]` + `pool.json()`, OTel telemetry, online migrations + hazard analysis, app testing harness | Planned |
