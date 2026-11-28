# Act I · Chapter 2 — PATCH, `RETURNING OLD/NEW` & Guardrails

Night 2 brings three classic backend bugs before 2:00 AM:

1. **The Accidental `NULL` Wipe:** Pip Kinabatangan (a Bornean Pygmy elephant) opts into marketing emails. A naive `UPDATE` that sends `phone=None` for omitted fields accidentally erases Pip's phone number.
2. **The Lost Peanut Points:** Two reception desks credit Pip's loyalty points at the same time — read-modify-write in Python would drop one update.
3. **The Sleepy Intern:** Someone tries to run `pg.delete(Room)` without a `WHERE` clause and nearly deletes the entire building.

## Tri-State `UNSET` Patches

`pgdorm` distinguishes three states per field: `pg.UNSET` (leave the column untouched), `None` (explicitly write SQL `NULL`), and a concrete value (overwrite it). That matches HTTP `PATCH` semantics with zero boilerplate:

{{code: patch_and_returning#patch_guest}}

## Atomic Expressions, PG 18 `RETURNING OLD/NEW` & Typed Errors

Instead of reading a balance in Python and writing it back, Maya lets PostgreSQL 18 add `1_250` atomically on the server and return **both** `OLD` and `NEW` values in **1 RTT** via `pg.old(...)` and `pg.new(...)`.

And when bad writes hit PostgreSQL constraints, `pgdorm` surfaces typed exceptions (`UniqueViolationError`, `CheckViolationError`, `ForeignKeyViolationError`) carrying `err.constraint` so you never regex-parse error strings. Meanwhile, a bare `DELETE` or `UPDATE` without `.where(...)` is refused **before it even touches the network** via `pg.UnsafeDmlError`.

{{code: patch_and_returning#run}}

!!! tip "When you genuinely want a full-table write"
    Pass `.allow_full_table(reason="...")` explicitly — the reason string makes code reviews self-documenting and prevents midnight disasters.
