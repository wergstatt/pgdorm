# Act II · Chapter 6 — No Double Bookings (`WITHOUT OVERLAPS`)

Friday night rush: Jumbo books Penthouse 304 for July 10–13, and Pip books the very same penthouse for July 13–16 (back-to-back check-out / check-in). Then Manny clicks "Book Penthouse 304" for **July 12–14** at the exact same millisecond as another desk clerk.

Application-level `SELECT COUNT(*)` checks race under concurrency. PostgreSQL 18 solves this natively inside the primary key itself:

```sql
PRIMARY KEY ("room_id", "stay" WITHOUT OVERLAPS)
```

## Temporal Keys in `examples/schema.py`

Half-open date ranges `[check_in, check_out)` make turnover days effortless — `[Jul 10, Jul 13)` and `[Jul 13, Jul 16)` touch cleanly without overlapping, while `[Jul 12, Jul 14)` collides with both. `Rate` applies the exact same guard via `pg.TemporalUnique(...)` so summer and autumn pricing can never overlap for the same room category.

{{schema: RoomAssignment, Rate}}

## Enforcing Zero Double Bookings at the Database Layer

Notice how the conflict-finder query (`RoomAssignment.stay.overlaps(...)`, compiled to PostgreSQL's `&&` operator) rides straight on the GiST temporal primary key index (`room_assignment_pkey`), verified live with `pool.explain(..., disable_seqscan=True)`:

{{code: temporal_bookings#guard_room_assignments}}

## Non-Overlapping Seasonal Rates

{{code: temporal_bookings#guard_seasonal_rates}}

!!! note "Deep Dive"
    See `tests/features/pg18/README.md` for PostgreSQL 18 temporal key DDL, range codecs, and GiST planner snapshots.
