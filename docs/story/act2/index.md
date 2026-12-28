# Act II — Relational Modeling, Concurrency & Queues

<!-- dorm:comic scene=closet -->
> *Week 2. Word got out. Every room in Lisbon is booked, half the guests brought relatives, and two elephants claim they reserved the penthouse for Friday.*
>
> **👩‍💻 Maya (worried):** Last week we had one guest and a brass suitcase. Tonight we have group bookings, three payment methods, and a housekeeping riot.
>
> **🦛 Otis (happy):** Good news: PostgreSQL was built for full houses. Let's make the schema carry the weight.

**Week 2, Monday to Sunday.** Act I put guests and rooms on disk. Act II connects them: group bookings and line-item folios, PostgreSQL temporal keys that make double bookings impossible, polymorphic payments and maintenance tasks backed by real foreign keys, and a transactional work queue with zero external brokers.

## This week's shifts

<!-- dorm:chapters 2 -->
| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 5 | [Group Bookings & Folios](../05_joins_and_folios.md) | Joins that write themselves, refuse to be ambiguous, and load parents plus children in 1 round trip. | `JOIN … USING` `JoinLintError` `link tables` |
| 6 | [No Double Bookings](../06_temporal_bookings.md) | PostgreSQL forbids double bookings inside a temporal unique constraint. | `TemporalUnique` `WITHOUT OVERLAPS` `Range[date]` |
| 7 | [Payments & Chores](../07_inheritance_payments_tasks.md) | Polymorphic models backed by real foreign keys instead of magic strings. | `discriminator()` `single-table inheritance` `1:1 FK composition` |
| 8 | [The 3 AM Task Board](../08_transactions_locks_queue.md) | A transactional work queue with no broker: PostgreSQL does the locking and the messaging. | `savepoint()` `advisory_xact_lock()` `retry_transaction()` |
<!-- /dorm:chapters -->

## The Act II schema

Six core tables join the building from [`examples/schema/__init__.py`](../../../examples/schema/__init__.py): `Booking` and `BookingGuest` for group stays, `Charge` for line-item bills, `RoomAssignment` and `Rate` with temporal constraints, `Payment` and `Task` (single-table inheritance), and `RoomFixture` / `Bath` / `TrunkShower` (1:1 unique-FK composition).

<!-- dorm:schema Booking, BookingGuest, Charge, RoomAssignment -->
<!-- /dorm:schema -->

Here is the Act II data model rendered directly from those classes:

<!-- dorm:erd act2 -->
<!-- /dorm:erd -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 4 · A Mammoth at the Kiosk](../04_column_types_and_ddl.md) | [Chapter 5 · Group Bookings & Folios →](../05_joins_and_folios.md) |
<!-- /dorm:nav -->
