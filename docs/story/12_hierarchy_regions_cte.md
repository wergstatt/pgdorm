# Act III · Chapter 12 — Regional Trees (`recursive_cte` & Set Ops)

The Elephant Dormitory expands beyond Portugal into Spain. Regions form a tree (`Europe` → `Iberia` → `Portugal` → `Lisbon Coast`, and `Spain` → `Madrid`) via the self-referencing `Region.parent_region_id` foreign key.

## The Self-Referencing `Region` Table

{{schema: Region}}

## Typed Self-Joins, `WITH RECURSIVE` (`SEARCH` & `CYCLE`) & Set Operations

- **`Region.alias("parent")`** lets Maya self-join a table cleanly with full type safety and FK validation (`via=Region.parent_region_id`).
- **`pg.recursive_cte(...)`** emits PostgreSQL `WITH RECURSIVE` plus native PostgreSQL 14+ **`SEARCH DEPTH FIRST`** ordering and **`CYCLE`** protection — completely typed, with zero raw SQL.
- **`pg.except_(...)`** and **`pg.union_all(...)`** compose queries cleanly while automatically renumbering `$1, $2, ...` bind parameters across arms.

{{code: hierarchy_regions_cte#seed_european_regions}}

{{code: hierarchy_regions_cte#traverse_regions_and_set_ops}}

!!! note "Deep Dive"
    See `tests/sql/graph/README.md` for `recursive_cte` `SEARCH`/`CYCLE` snapshots and `UNION`/`INTERSECT`/`EXCEPT` parameter renumbering.
