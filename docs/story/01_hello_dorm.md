# Act I · Chapter 1 — First Check-In (CRUD)

Five minutes past midnight, **Jumbo Kalahari** — a polite five-ton Savanna elephant carrying a brass suitcase — strolls into the lobby. Maya needs the four basics working right now: open the dormitory record, check Jumbo in, look him up, upgrade his loyalty tier, and check him out cleanly.

## Why `pgdorm` Shines Even on Trivial CRUD

- `await pool.create_all(*ACT1_TABLES)` creates tables in topological dependency order and **idempotently seeds** every `TypeTable` (`SpeciesType`, `RoomCategoryType`, `LoyaltyTierType`).
- `.returning(Guest)` hands back everything PostgreSQL 18 generated on the server — the identity PK, the `UUIDv7` badge ID, defaults (`check_in=15:00`, `loyalty_tier=CALF`), and the PG 18 `VIRTUAL` generated `full_name` — in the **same round trip**.
- `.one()` returns a strict `Guest` (raising `pg.NoResultError` if missing), while `.one_or_none()` returns `Guest | None` when "not found" is an expected outcome.

## Complete Runnable Example

Notice the inline `# =>` comments beneath each `print(...)`: they document the exact live output and are verified automatically against PostgreSQL 18 in `tests/test_examples.py`.

{{code: hello_dorm}}

!!! note "Deep Dive"
    Want to inspect the compiled SQL, `syrupy` snapshots, and `EXPLAIN` plans behind core CRUD? See `tests/quickstart/README.md` in the repository.
