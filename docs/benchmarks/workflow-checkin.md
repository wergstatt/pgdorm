# 17 · Check-In & Billing Workflow (`workflow_checkin`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

A real-world, **network-dominant** check-in workflow inside a single PostgreSQL transaction:

1. **Wave 1 — 3 independent reads** (guest profile, assigned room + floor, and the guest's prior stay count).
2. **Python business rules** (compute floor-adjusted nightly rate, loyalty-tier discount, city tax, repeat-guest service fee, and loyalty tier promotion).
3. **Wave 2 — 6 writes + `COMMIT`** (insert `booking`, 3 itemized `charge` rows, 1 `payment`, update `guest.loyalty_tier_id`, and commit).

Because Wave 2 genuinely depends on Python business logic computed from Wave 1, **2 network round-trips** is the physical lower bound. Conventional ORMs execute each statement sequentially (`BEGIN`, 3 `SELECT`s, `INSERT booking`, `INSERT charges`, `INSERT payment`, `UPDATE guest`, `COMMIT`), burning **9–12 RTTs** per request — **90–120 ms of pure wire waiting** at 10 ms/RTT. `pgdorm` fuses Wave 1 (`BEGIN` + 3 reads) into **RTT 1** and Wave 2 (`INSERT booking` + 3× `currval()` charges + payment + `UPDATE guest` + `COMMIT`) into **RTT 2**.

## Chart & metrics

![Check-In & Billing Workflow benchmark chart](../assets/art/diagrams/bench-workflow-checkin.svg)

<!-- dorm:bench workflow_checkin -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| **pgdorm** | **11.2M** (7.0M + 4.1M) | 2 | 0.66 ms | 4.02 ms |
| SQLDataclass | **11.7M** (5.8M + 5.9M) | 9 | 0.26 ms | 4.82 ms |
| Iceaxe | **11.7M** (4.8M + 6.9M) | 9 | 0.27 ms | 5.26 ms |
| Oxyde | **13.4M** (5.3M + 8.1M) | 11 | 0.23 ms | 5.07 ms |
| Django ORM | **15.0M** (7.0M + 8.0M) | 9 | 0.22 ms | 6.23 ms |
| SQLModel | **16.6M** (9.5M + 7.1M) | 9 | 0.27 ms | 6.53 ms |
| SQLAlchemy 2 | **18.4M** (9.0M + 9.4M) | 9 | 0.28 ms | 6.25 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why network-dominant workflows multiply pipelining wins**
>
> Flip the **Network Latency** switcher above from **Localhost (0 ms)** to **One-Zone (1 ms)** and **Remote (10 ms)**:
>
> - Every eliminated round-trip saves a full network turnaround *and* avoids holding row locks across idle TCP waits.
> - Pairing `tx.pipeline(commit=True)` with [`pgd.prepare()`](../guide/prepared-queries.md) eliminates per-call AST compilation across all 9 statements on top of the **4.5×–6× RTT reduction** (`2` RTTs vs `9–12` RTTs across peers), beating every Python contender even on `0 ms` localhost and widening the lead dramatically at `1 ms/RTT` and `10 ms/RTT`.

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
