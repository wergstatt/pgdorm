# 21 · Contended Row Lock (`contended_booking`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

**16 concurrent clients** sharing an **8-connection pool** compete to update the **same hot `room_stock` row** (`SELECT ... FOR UPDATE`, compute price + 19% VAT + resort fee in Python, decrement `free = free - 1`, insert 1 booking + 3 charges, and `COMMIT`), measured over a **separate-process delayed TCP proxy** (`bench/proxy_proc.py`) at both **0 ms** and **1 ms** real network delay. After every window, we assert `initial_free - final_free == successful_txs`, `bookings == successful_txs`, and `charges == 3 × successful_txs` (zero lost updates).

## Throughput & latency (real network delay)

![Contended row lock throughput chart](../assets/art/diagrams/bench-contended-booking.svg)

<!-- dorm:bench contended_booking -->
| ORM | 0 ms Throughput | 1 ms Throughput | 1 ms p50 / p95 | RTTs/op (Lock-held) | Client CPU/op | Measured Ping |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 781 ops/s | **314 ops/s** | 39.19 / 109.61 ms | **2.00** (1) | 3.9M | 2.03 ms |
| SQLModel | 724 ops/s | **157 ops/s** | 75.65 / 106.29 ms | **4.00** (3) | 1.9M | 2.12 ms |
| SQLAlchemy 2 | 729 ops/s | **153 ops/s** | 75.77 / 112.35 ms | **4.00** (3) | 1.9M | 2.33 ms |
| SQLDataclass | 729 ops/s | **149 ops/s** | 80.05 / 164.27 ms | **4.00** (3) | 1.9M | 2.11 ms |
| Iceaxe | 471 ops/s | **80 ops/s** | 151.74 / 375.40 ms | **7.00** (6) | 2.9M | 2.21 ms |
| Django ORM | 370 ops/s | **75 ops/s** | 49.72 / 2576.32 ms | **6.08** (5) | 4.6M | 1.78 ms |
| Oxyde | 428 ops/s | **72 ops/s** | 160.19 / 240.57 ms | **7.41** (6) | 3.3M | 2.28 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Why lock-held RTTs set the hard throughput ceiling**
>
> Under `SELECT ... FOR UPDATE` contention on one hot row, PostgreSQL serializes transactions for the entire duration the row lock is held. Once RTT 1 acquires the lock and returns the stock price, `pgdorm` fuses the `UPDATE room_stock`, `INSERT checkout_booking`, three `INSERT checkout_charge` statements (`currval`), and `COMMIT` into **1 single lock-held RTT** (`tx.pipeline(commit=True)` — **2.00 total RTTs/op**). Multi-RTT peers hold the row lock for `2–6+` network round trips before `COMMIT` arrives, directly cutting maximum sustainable `ops/s` under real network delay.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday contended_booking -->
All rankings and charts above use each peer's **hand-tuned** zero-raw-SQL adapter. Below is how the same workload behaves using the **official-docs everyday ORM path** (shown for context only; never used in headlines or mosaic scores).

| Peer | Variant | 1 ms Throughput | p50 / p95 | RTTs/op | Everyday LOC | Official Docs |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| SQLAlchemy 2 | Tuned (ranked) | **153 ops/s** | 75.77 / 112.35 ms | 4.00 | — | — |
| SQLAlchemy 2 | Everyday ORM | 67 ops/s | 229.01 / 295.84 ms | 6.00 | 32 | [Docs](https://docs.sqlalchemy.org/en/20/core/selectable.html#sqlalchemy.sql.expression.GenerativeSelect.with_for_update) |
| Django ORM | Tuned (ranked) | **75 ops/s** | 49.72 / 2576.32 ms | 6.08 | — | — |
| Django ORM | Everyday ORM | 48 ops/s | 86.09 / 2700.78 ms | 8.12 | 21 | [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#select-for-update) |

<details class="contender" data-label="SQLAlchemy 2 (everyday)" markdown="1">
<summary>SQLAlchemy 2 — Everyday ORM (32 LOC)</summary>

with_for_update() + ORM attribute update + add/flush/add_all + commit · [`everyday_sa.py`](../../bench/adapters/everyday_sa.py) · [Docs](https://docs.sqlalchemy.org/en/20/core/selectable.html#sqlalchemy.sql.expression.GenerativeSelect.with_for_update)

```python title="bench/adapters/everyday_sa.py"
async def contended_book_one_everyday(self, stock_id: int, seq: int) -> int:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        stock = (
            await s.execute(
                select(self._stock_cls)
                .where(self._stock_cls.room_stock_id == stock_id)
                .with_for_update()
            )
        ).scalar_one()
        booking, charges = compute_stock_booking(Decimal(stock.price), seq)
        stock.free -= 1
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
    return int(bk.checkout_booking_id)
```

</details>
<details class="contender" data-label="Django ORM (everyday)" markdown="1">
<summary>Django ORM — Everyday ORM (21 LOC)</summary>

select_for_update().get() + save(update_fields) + create + bulk_create · [`everyday_django.py`](../../bench/adapters/everyday_django.py) · [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#select-for-update)

```python title="bench/adapters/everyday_django.py"
def contended_book_one_everyday_sync(self, stock_id: int, seq: int) -> int:
    (dj_stock,) = build_django_load_models()
    with transaction.atomic():
        stock = dj_stock.objects.select_for_update().get(pk=stock_id)
        booking, charges = compute_stock_booking(Decimal(stock.price), seq)
        stock.free -= 1
        stock.save(update_fields=["free"])
        bk = self._Booking.objects.create(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        for c in charges:
            self._Charge.objects.create(
                checkout_booking_id=bk.checkout_booking_id,
                description=c.description,
                quantity=c.quantity,
                unit_price=c.unit_price,
            )
    return int(bk.checkout_booking_id)
```

</details>
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code contended_booking -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 18 · Escalation Chain](workflow-escalation.md) | [22 · 8-Query Dashboard →](dashboard-queries.md) |
<!-- /dorm:nav -->
