# 17 · Check-In & Billing Workflow (`workflow_checkin`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

A real-world, **network-dominant** check-in workflow inside a single PostgreSQL transaction:

1. **Wave 1 — 3 independent reads** (guest profile, assigned room + floor, and the guest's prior stay count).
2. **Python business rules** (compute floor-adjusted nightly rate, loyalty-tier discount, city tax, repeat-guest service fee, and loyalty tier promotion).
3. **Wave 2 — 6 writes + `COMMIT`** (insert `booking`, 3 itemized `charge` rows, 1 `payment`, update `guest.loyalty_tier_id`, and commit).

Because Wave 2 genuinely depends on Python business logic computed from Wave 1, **2 network round-trips** is the physical lower bound inside a real PostgreSQL transaction. Even when `SQLDataclass`, `SQLAlchemy 2`, and `SQLModel` fuse Wave 1 into a single scalar-subquery `SELECT` and Wave 2 into a single writable CTE inside `BEGIN…COMMIT`, they still require **4 RTTs** (`BEGIN` + Wave 1 + Wave 2 + `COMMIT`, **40 ms** of wire waiting at 10 ms/RTT); sequential ORMs (`Iceaxe`, `Django ORM`, `Oxyde`) burn **9–12 RTTs** (**90–120 ms** at 10 ms/RTT). `pgdorm` fuses `BEGIN` + all 3 Wave 1 reads into **RTT 1** and all 6 Wave 2 writes (`INSERT booking` + 3× `currval()` charges + payment + `UPDATE guest`) + `COMMIT` into **RTT 2**.

## Chart & metrics

![Check-In & Billing Workflow benchmark chart](../assets/art/diagrams/bench-workflow-checkin.svg)

<!-- dorm:bench workflow_checkin -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| SQLDataclass | **6.5M** (1.6M + 4.9M) | 4 | 0.22 ms | 2.95 ms |
| SQLModel | **6.8M** (2.2M + 4.7M) | 4 | 0.21 ms | 3.28 ms |
| SQLAlchemy 2 | **7.1M** (2.0M + 5.1M) | 4 | 0.21 ms | 3.54 ms |
| **pgdorm** | **11.1M** (7.0M + 4.1M) | 2 | 0.60 ms | 3.81 ms |
| Iceaxe | **11.4M** (4.8M + 6.6M) | 9 | 0.28 ms | 4.77 ms |
| Oxyde | **12.5M** (5.4M + 7.1M) | 11 | 0.26 ms | 6.00 ms |
| Django ORM | **15.2M** (7.0M + 8.3M) | 9 | 0.18 ms | 6.06 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why network-dominant workflows multiply pipelining wins**
>
> Flip the **Network Latency** switcher above from **Localhost (0 ms)** to **One-Zone (1 ms)** and **Remote (10 ms)**:
>
> - Every eliminated round-trip saves a full network turnaround *and* avoids holding row locks across idle TCP waits.
> - Pairing `tx.pipeline(commit=True)` with [`pgd.prepare()`](../guide/prepared-queries.md) eliminates per-call AST compilation across all 9 statements while achieving a **2×–6× RTT reduction** (`2` RTTs vs `4–12` RTTs across every peer inside a real `BEGIN…COMMIT` transaction). On `0 ms` localhost, the 4-RTT SA Core adapters (`SQLDataclass`/`SQLAlchemy 2`/`SQLModel`) edge ahead on client CPU (`6.0M–6.9M` vs `10.9M` total instr), but as soon as traffic hits a real network (`1 ms/RTT` One-Zone and `10 ms/RTT` Remote), `pgdorm`'s 2-RTT pipeline beats **every single peer** cleanly.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday workflow_checkin -->
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code workflow_checkin -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 16 · Job Queue Claim](work-queue-claim.md) | [18 · Escalation Chain →](workflow-escalation.md) |
<!-- /dorm:nav -->
