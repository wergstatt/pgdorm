# 1 · Multi-Statement Transaction (`pipeline_tx`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Insert **1 booking + 3 child charges + commit** atomically inside a single database transaction. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pgd.fn.currval()`, and `COMMIT` into **1 single wire round trip** via `tx.pipeline(commit=True)`. We benchmark **both** ad-hoc AST compilation per call and compile-once `pgd.prepare()` templates.

## Chart & metrics

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **1** | **3.7M** (1.4M + 2.3M) | 0.14 ms | 339 B / 56 B | 3.18 ms (IQR 2.02) |
| SQLDataclass | **1** | **18.6M** (1.0M + 17.5M) | 0.10 ms | 339 B / 56 B | 3.57 ms (IQR 3.22) |
| **pgdorm** | **1** | **22.8M** (2.9M + 19.8M) | 0.16 ms | 442 B / 1.1 KiB | 6.20 ms (IQR 7.34) |
| SQLAlchemy 2 | **1** | **45.4M** (1.4M + 43.9M) | 0.14 ms | 339 B / 56 B | 3.99 ms (IQR 2.91) |
| Django ORM | **4** | **19.6M** (2.4M + 17.2M) | 0.06 ms | 729 B / 240 B | 3.71 ms (IQR 0.79) |
| Iceaxe | **4** | **35.0M** (2.1M + 32.9M) | 0.11 ms | 479 B / 207 B | 2.61 ms (IQR 1.50) |
| Oxyde | **6** | **23.4M** (2.3M + 21.1M) | 0.09 ms | 545 B / 429 B | 2.77 ms (IQR 0.45) |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why RTTs dominate once you leave localhost**
>
> Every ORM above ran against local Docker, where 4 extra round trips cost under a millisecond. On a networked deployment, `RTTs × your DB ping` sets the network latency floor delta: at a **2 ms** ping, `1 RTT` adds **2 ms** while `4–6 RTTs` (`Iceaxe`, `Django ORM`, `Oxyde`) add **8–12 ms** before PostgreSQL executes a single byte. Keep the client-side cost in view too: on tiny sub-millisecond localhost transactions, per-call client overhead can outweigh 1–2 extra RTTs, so measure on your actual network path to confirm the crossover.
>
> Note the client CPU trade-off on `0 ms` localhost: `pgdorm`'s pure-Python pipeline execution (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->5.5M<!-- /dorm:benchval -->` ad-hoc / `<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->2.9M<!-- /dorm:benchval -->` prepared client instructions) retires more client instructions than sync Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`), Cython `Iceaxe`, or hand-assembled `AUTOCOMMIT` writable CTEs in `SQLDataclass`/`SQLAlchemy 2`/`SQLModel` (which also complete in `1` RTT at `2.9M–3.7M` total instructions). `pgdorm` holds **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->1–6<!-- /dorm:benchval -->` RTTs — winning decisively over multi-RTT peers (`Iceaxe`, `Django ORM`, `Oxyde`, `4–6` RTTs) as soon as network ping reaches `1 ms/RTT`, while preserving composable multi-statement `tx.pipeline(commit=True)` semantics (needed on [Workload 14](rls-tenant-query.md) and [Workloads 17–18](workflow-checkin.md)). Hoisting [`pgd.prepare()`](../guide/prepared-queries.md) keeps SQL templates pre-compiled at import time even when `prepared_statements=False` behind PgBouncer.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday pipeline_tx -->
All rankings and charts above use each peer's **hand-tuned** zero-raw-SQL adapter. Below is how the same workload behaves using the **official-docs everyday ORM path** (shown for context only; never used in headlines or mosaic scores).

| Peer | Variant | RTTs | Instr (Client + PG) | Peak Py | ms (med) | Everyday LOC | Official Docs |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| SQLAlchemy 2 | Tuned (ranked) | **1** | **45.4M** (1.4M + 43.9M) | 281.3 KiB | 3.99 ms | — | — |
| SQLAlchemy 2 | Everyday ORM | 4 | **31.5M** (3.9M + 27.6M) | 308.6 KiB | 4.40 ms | 25 | [Docs](https://docs.sqlalchemy.org/en/20/orm/session_basics.html#adding-and-updating-objects) |
| Django ORM | Tuned (ranked) | **4** | **19.6M** (2.4M + 17.2M) | 21.0 KiB | 3.71 ms | — | — |
| Django ORM | Everyday ORM | 4 | **10.8M** (2.4M + 8.4M) | 20.6 KiB | 2.83 ms | 22 | [Docs](https://docs.djangoproject.com/en/stable/topics/db/transactions/#controlling-transactions-explicitly) |

<details class="contender" data-label="SQLAlchemy 2 (everyday)" markdown="1">
<summary>SQLAlchemy 2 — Everyday ORM (25 LOC)</summary>

session.add(booking) + flush() + add_all(charges) + commit() · [`everyday_sa.py`](../../bench/adapters/everyday_sa.py) · [Docs](https://docs.sqlalchemy.org/en/20/orm/session_basics.html#adding-and-updating-objects)

```python title="bench/adapters/everyday_sa.py"
async def tx_checkout_everyday(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        bk = self._booking_cls(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        s.add(bk)
        await s.flush()
        s.add_all(
            [
                self._charge_cls(
                    checkout_booking_id=bk.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for c in charges
            ]
        )
    return int(bk.checkout_booking_id), len(charges)
```

</details>
<details class="contender" data-label="Django ORM (everyday)" markdown="1">
<summary>Django ORM — Everyday ORM (22 LOC)</summary>

transaction.atomic() + Booking.objects.create() + Charge.objects.bulk_create() · [`everyday_django.py`](../../bench/adapters/everyday_django.py) · [Docs](https://docs.djangoproject.com/en/stable/topics/db/transactions/#controlling-transactions-explicitly)

```python title="bench/adapters/everyday_django.py"
async def tx_checkout_everyday(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    with transaction.atomic():
        bk = self._Booking.objects.create(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        self._Charge.objects.bulk_create(
            [
                self._Charge(
                    checkout_booking_id=bk.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for c in charges
            ]
        )
    return int(bk.checkout_booking_id), len(charges)
```

</details>
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code pipeline_tx -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Benchmarks](index.md) | [2 · Bulk Insert →](bulk-insert.md) |
<!-- /dorm:nav -->
