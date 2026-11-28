# Act I · Chapter 3 — Outfitting 20 Rooms & Herd Upserts

Night 3: a travel agency books an entire migrating herd — Savanna, Forest, and Mammoth guests arriving on the same ferry. Meanwhile, Maya still hasn't populated the hostel's 12 rooms across three floors.

If Maya runs a `for` loop calling `insert(...)` 12 times, that's 12 network round trips. If she builds a dynamic `IN ($1, $2, ..., $N)` query for guest lookups, PostgreSQL caches a **different prepared statement** for every batch size and pollutes `pg_stat_statements`.

## Atomic Multi-Row Outfitting

Wrapping the dormitory creation and `pg.insert_many(Room, rooms).returning(Room)` inside `async with pool.transaction() as tx:` guarantees the hostel and all its rooms appear together or not at all, returned in exact input order:

{{code: bulk_insert_and_upsert#outfit_dormitory}}

## `O(1)` `pg_stat_statements`: `UNNEST`, `= ANY($1)` & Herd Upserts

- **`pg.insert_many(Guest, ...)`** binds one binary array per column through `UNNEST(...) WITH ORDINALITY ORDER BY u.ord`. Three guests or 3,000 share the **exact same SQL text** and a single prepared statement.
- **`.in_any([...])`** always emits `= ANY($1)` instead of variable-length `IN (...)`.
- **`.on_conflict_do_update(Guest.email, update_cols=...)`** lets Maya sync refreshed travel-agency profiles in one statement: known guests update only their name and phone (preserving loyalty tier and opt-in!), while newcomers like Pip are inserted cleanly.

{{code: bulk_insert_and_upsert#import_and_sync_herd}}

!!! note "Watch the SQL invariants"
    Notice how the example asserts `'unnest(' in compiled_bulk.sql` and `'ANY($1)' in compiled_lookup.sql` right inside its verified `# =>` output. If an ORM refactor ever regressed those invariants, `tests/test_examples.py` would fail immediately.
