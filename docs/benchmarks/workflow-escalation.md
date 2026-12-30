# 18 · Sequential Chain Escalation (`workflow_escalation`)

[← All benchmarks](index.md) · **Related chapter:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

The flip side of [Workload 17](workflow-checkin.md): a **strictly data-dependent 6-hop approval & escalation chain** inside one transaction, where every read depends on the foreign key returned by the previous query:

1. `Booking` → reads `nights`
2. `RoomAssignment` → looks up by `booking_id` and reads `room_id`
3. `Room` → reads `floor` and `dormitory_id`
4. `Dormitory` → reads `region_id`
5. `Region` → reads `code` → Python policy rule computes escalation surcharge & new status
6. **Final write wave** → inserts an escalation `Charge`, updates `Booking.status_id`, and commits.

Because hops 1–5 are strictly serial, **no ORM can pipeline them away**. `pgdorm` still saves 2–5 round-trips by fusing lazy `BEGIN` into Hop 1 and fusing the final `INSERT` + `UPDATE` + `COMMIT` into Hop 6 (**6 RTTs** vs **8–11 RTTs** in peers), while openly showing the **60 ms network floor** at Remote (10 ms/RTT) latency.

## Chart & metrics

![Sequential Chain Escalation benchmark chart](../assets/art/diagrams/bench-workflow-escalation.svg)

<!-- dorm:bench workflow_escalation -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| Iceaxe | **9.6M** (4.1M + 5.5M) | 9 | 0.17 ms | 4.51 ms |
| SQLDataclass | **10.3M** (4.3M + 5.9M) | 8 | 0.17 ms | 4.42 ms |
| **pgdorm** | **10.4M** (5.3M + 5.1M) | 6 | 0.15 ms | 3.43 ms |
| SQLAlchemy 2 | **11.2M** (5.2M + 6.0M) | 8 | 0.18 ms | 5.34 ms |
| SQLModel | **11.5M** (5.5M + 6.0M) | 8 | 0.17 ms | 5.19 ms |
| Oxyde | **12.1M** (4.9M + 7.2M) | 11 | 0.19 ms | 4.87 ms |
| Django ORM | **13.7M** (6.1M + 7.6M) | 9 | 0.13 ms | 5.63 ms |
<!-- /dorm:bench -->

> [!NOTE]
> **The architectural lesson behind the "network-dominant" malaise**
>
> Flip the **Network Latency** switcher to **Remote (10 ms)**: every ORM spends 60–110 ms waiting on TCP sockets even though PostgreSQL executes all 7 queries in under 1 ms of server CPU. Pipelining fixes independent waves ([Workload 17](workflow-checkin.md)); for strictly serial metadata chains, the only true cure is collapsing hops 1–5 into a single typed `JOIN` (like [Workload 7](deep-join-graph.md)) so the whole workflow drops from 6 RTTs back to **2 RTTs**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code workflow_escalation -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 17 · Check-In Workflow](workflow-checkin.md) | [21 · Contended Lock →](contended-booking.md) |
<!-- /dorm:nav -->
