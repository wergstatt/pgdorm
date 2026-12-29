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
| SQLModel | **6.6M** (2.2M + 4.4M) | 4 | 0.22 ms | 3.30 ms |
| SQLAlchemy 2 | **8.3M** (2.1M + 6.3M) | 4 | 0.24 ms | 4.05 ms |
| **pgdorm** | **9.2M** (4.9M + 4.4M) | 2 | 0.32 ms | 2.66 ms |
| Django ORM | **15.2M** (7.1M + 8.1M) | 9 | 0.19 ms | 5.84 ms |
| SQLDataclass | **62.5M** (1.7M + 60.9M) | 4 | 0.22 ms | 3.61 ms |
| Oxyde | **65.8M** (5.4M + 60.4M) | 12 | 0.28 ms | 6.72 ms |
| Iceaxe | **138.0M** (4.9M + 133.0M) | 9 | 0.24 ms | 6.80 ms |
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
All rankings and charts above use each peer's **hand-tuned** zero-raw-SQL adapter. Below is how the same workload behaves using the **official-docs everyday ORM path** (shown for context only; never used in headlines or mosaic scores).

| Peer | Variant | RTTs | Instr (Client + PG) | Peak Py | ms (med) | Everyday LOC | Official Docs |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| SQLAlchemy 2 | Tuned (ranked) | **4** | **8.3M** (2.1M + 6.3M) | 284.4 KiB | 4.05 ms | — | — |
| SQLAlchemy 2 | Everyday ORM | 8 | **58.8M** (7.7M + 51.1M) | 326.8 KiB | 6.53 ms | 49 | [Docs](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html) |
| Django ORM | Tuned (ranked) | **9** | **15.2M** (7.1M + 8.1M) | 30.8 KiB | 5.84 ms | — | — |
| Django ORM | Everyday ORM | 9 | **15.8M** (7.3M + 8.5M) | 32.9 KiB | 6.31 ms | 35 | [Docs](https://docs.djangoproject.com/en/stable/topics/db/transactions/) |

<details class="contender" data-label="SQLAlchemy 2 (everyday)" markdown="1">
<summary>SQLAlchemy 2 — Everyday ORM (49 LOC)</summary>

Standard AsyncSession sequential reads + add/flush/update + commit · [`everyday_sa.py`](../../bench/adapters/everyday_sa.py) · [Docs](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html)

```python title="bench/adapters/everyday_sa.py"
async def workflow_checkin_everyday(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        guest = await s.get(SaGuest, guest_id)
        assert guest is not None
        floor, room_number = (
            await s.execute(
                select(SaRoom.floor, SaRoom.number)
                .join(SaRoomAssignment, SaRoomAssignment.room_id == SaRoom.room_id)
                .where(SaRoomAssignment.room_assignment_id == assignment_id)
            )
        ).one()
        prior = (
            await s.execute(
                select(SaBooking.booking_id).where(SaBooking.guest_id == guest_id).limit(10)
            )
        ).all()
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=floor,
            room_number=room_number,
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(prior),
            nights=nights,
        )
        bk = SaBooking(
            guest_id=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        s.add(bk)
        await s.flush()
        s.add_all(
            [
                SaCharge(booking_id=bk.booking_id, description=desc, amount=amt)
                for desc, amt in charges
            ]
        )
        s.add(
            SaPayment(
                booking_id=bk.booking_id,
                payment_method_id=int(PaymentMethod.CARD),
                amount=total_eur,
            )
        )
        guest.loyalty_tier_id = new_tier
    return int(bk.booking_id), total_eur
```

</details>
<details class="contender" data-label="Django ORM (everyday)" markdown="1">
<summary>Django ORM — Everyday ORM (35 LOC)</summary>

transaction.atomic() with ORM get/filter/create/bulk_create/update · [`everyday_django.py`](../../bench/adapters/everyday_django.py) · [Docs](https://docs.djangoproject.com/en/stable/topics/db/transactions/)

```python title="bench/adapters/everyday_django.py"
async def workflow_checkin_everyday(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    _, _, _, dj_guest, dj_booking, dj_assign, dj_charge, dj_payment = build_django_stay_models()
    with transaction.atomic():
        guest = dj_guest.objects.get(pk=guest_id)
        asn = dj_assign.objects.select_related("room").get(pk=assignment_id)
        prior_count = dj_booking.objects.filter(guest_id=guest_id)[:10].count()
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=asn.room.floor,
            room_number=asn.room.number,
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=prior_count,
            nights=nights,
        )
        bk = dj_booking.objects.create(
            guest_id=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        dj_charge.objects.bulk_create(
            [
                dj_charge(booking_id=bk.booking_id, description=desc, amount=amt)
                for desc, amt in charges
            ]
        )
        dj_payment.objects.create(
            booking_id=bk.booking_id,
            payment_method_id=int(PaymentMethod.CARD),
            amount=total_eur,
        )
        guest.loyalty_tier_id = new_tier
        guest.save(update_fields=["loyalty_tier_id"])
    return int(bk.booking_id), total_eur
```

</details>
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
