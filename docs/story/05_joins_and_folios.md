# Act II · Chapter 5 — Herd Bookings, Links & 2-RTT Folios

Week 2 at The Elephant Dormitory. Jumbo checks in again — this time bringing his calf **Nala** — while Manny shares a group booking with Pip. Both bookings rack up itemized folio charges (nightly rates, roasted peanut buckets, and a glacier mud soak).

Maya immediately hits two classic ORM traps:

1. **Silent join bugs:** Mixing up symmetric foreign keys (`booking_id` → `booking_id`) with role-named foreign keys (`primary_guest_id` → `guest_id`), or accidentally joining on an unindexed column.
2. **Cartesian row explosion:** Joining `Booking → Charge` and `Booking → BookingGuest` in one giant `LEFT JOIN` multiplies 2 guests × 10 charges into 20 duplicate rows.

## The Act II Relational Schema

`BookingGuest` is a many-to-many link table with its own `<table_name>_id` primary key plus `pg.Unique(booking_id, guest_id)`. `Charge.amount` is a **`STORED` generated column** (`quantity * unit_price`), so line totals can never go stale.

{{schema: Booking, BookingGuest, Charge}}

## Auto `JOIN ... USING`, `JoinLintError` & 2-RTT `split_load`

- Whenever FK and PK share the same column name (`booking_id`, `guest_id`), `pgdorm` emits concise `JOIN ... USING (...)` automatically.
- Passing `require_using=True` on a role-named FK (`Booking.primary_guest_id`) raises **`pg.JoinLintError`** immediately at compile time — forcing asymmetric joins to be explicit.
- **`pool.split_load(...)`** loads parents plus any number of child collections under one `REPEATABLE READ` snapshot in **2 total RTTs** (Wave 1: parents; Wave 2: pipelined `= ANY($1)` child queries + `COMMIT`), with zero Cartesian duplication.

{{code: joins_and_folios#create_group_bookings}}

{{code: joins_and_folios#demonstrate_joins_and_split_load}}

!!! note "Deep Dive"
    See `tests/relations/links/README.md` for composite multi-table `USING` joins and leftmost-prefix FK index deduplication.
