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
| Iceaxe | **10.4M** (4.1M + 6.3M) | 9 | 0.17 ms | 4.45 ms |
| Oxyde | **11.5M** (4.9M + 6.7M) | 10 | 0.17 ms | 4.61 ms |
| SQLDataclass | **11.8M** (5.5M + 6.3M) | 9 | 0.16 ms | 4.84 ms |
| SQLModel | **12.5M** (6.7M + 5.8M) | 8 | 0.14 ms | 5.48 ms |
| SQLAlchemy 2 | **14.3M** (6.5M + 7.8M) | 8 | 0.14 ms | 5.06 ms |
| **pgdorm** | **14.7M** (10.2M + 4.5M) | 6 | 0.18 ms | 4.34 ms |
| Django ORM | **24.3M** (6.2M + 18.0M) | 9 | 0.14 ms | 5.52 ms |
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
| [← 17 · Check-In Workflow](workflow-checkin.md) | [Trade-Offs & Design Choices →](trade-offs.md) |
<!-- /dorm:nav -->
