# Act IV · Chapter 17 — When Ducks & Polar Bears Audit the Dorm

The Polar Bears loved their Arrow feed so much that they told their cousins — a flock of embedded-SQL **Ducks** (**DuckDB**) — about The Elephant Dormitory. By Tuesday morning, the whole animal kingdom of the Python data stack is sitting in the lobby:

- **PostgreSQL 18 (The Elephant):** transactional source of truth running in a container hauled over by **Moby the Whale (Docker)**.
- **DuckDB (The Duck):** embedded analytical SQL engine that reads `pgdorm`'s Arrow stream directly and writes compressed **Parquet** archives.
- **Polars (The Polar Bear):** multi-threaded Rust DataFrame engine inspecting the Parquet snapshots — leaving the bamboo-chewing **Panda** from Legacy Finance amazed that nobody wrote a single `for row in rows:` loop.
- **Rust (Ferris the Crab) & Python:** gluing the zero-copy `__arrow_c_stream__` PyCapsule protocol together in milliseconds.

![Animal Kingdom Arrow Relay](../assets/animal_crossover.svg)

## The Zero-Copy Animal Relay

Because `pgdorm`'s `ArrowStream` **and** DuckDB's `DuckDBPyRelation` both implement the standard `__arrow_c_stream__` protocol:

1. **Elephant → Duck:** `con.from_arrow(await pool.copy_to_arrow(...))` streams binary PostgreSQL pages straight into DuckDB with zero Python row allocation.
2. **Duck → Parquet → Polar Bear:** DuckDB aggregates species tariffs in SQL and writes a Parquet archive that Polars reads directly.
3. **Duck → Elephant:** Passing a DuckDB relation directly to `await pool.copy_from_arrow(DoorEvent, duck_backfill)` streams audit rows **right back into PostgreSQL 18 `COPY FROM STDIN (FORMAT binary)`** — no intermediate CSVs, no Python dicts, no backend changes!

{{code: arrow_duckdb_lakehouse#seed_door_events}}

{{code: arrow_duckdb_lakehouse#relay_through_duckdb_and_polars}}

!!! tip "Why `__arrow_c_stream__` beats bespoke connectors"
    `pgdorm` doesn't need special-case DuckDB, Polars, PyArrow, or Pandas plugins. By speaking the standard Arrow C Data Interface in Rust, **every** animal in the Python data ecosystem interoperates zero-copy out of the box.
