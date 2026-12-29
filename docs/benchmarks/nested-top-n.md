# 20 · 2-Level Nested Top-N per Parent (`nested_top_n`)

[← All benchmarks](index.md) · **Related chapter:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

Fetch **50 guests**, each with only their **latest 3 bookings** (out of 200 bookings per guest, indexed on `(guest_id, booking_id DESC)`), and all **5 charges** on each of those 3 bookings (750 charges returned out of 50,000 stored). `pgdorm` expresses this directly in one typed 2-level nested `pgd.include(..., limit=3).include(...)` compiled to `CROSS JOIN LATERAL ... LIMIT $1` and decorrelated `ROW(...)` array aggregation in **1 RTT**. Tuned peers use SQLAlchemy Core `LATERAL` joins or Django `Window(RowNumber())` subqueries.

## Chart & metrics

![2-level nested top-N benchmark chart](../assets/art/diagrams/bench-nested-top-n.svg)

<!-- dorm:bench nested_top_n -->
| ORM | Instr (Client + PG) | Plan Rows Read | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **45.6M** (22.5M + 23.1M) | 950 | 673.1 KiB | **1** | 1.69 ms | 4.58 ms |
| SQLDataclass | **47.4M** (22.6M + 24.8M) | 950 | 673.0 KiB | **1** | 1.73 ms | 5.12 ms |
| **pgdorm** | **48.5M** (27.8M + 20.7M) | 950 | 335.6 KiB | **1** | 2.25 ms | 5.05 ms |
| SQLAlchemy 2 | **80.2M** (22.5M + 57.7M) | 950 | 673.1 KiB | **1** | 1.83 ms | 5.00 ms |
| Django ORM | **208.7M** (100.7M + 108.0M) | 10,000 | 1.22 MiB | **4** | 2.93 ms | 13.71 ms |
| Iceaxe | **432.2M** (191.5M + 240.7M) | 10,050 | 9.93 MiB | **3** | 5.64 ms | 19.95 ms |
| Oxyde | **1.08B** (315.0M + 766.5M) | n/a | 14.78 MiB | **6** | 11.21 ms | 35.74 ms |
<!-- /dorm:bench -->

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday nested_top_n -->
All rankings and charts above use each peer's **hand-tuned** zero-raw-SQL adapter. Below is how the same workload behaves using the **official-docs everyday ORM path** (shown for context only; never used in headlines or mosaic scores).

| Peer | Variant | RTTs | Instr (Client + PG) | Peak Py | ms (med) | Everyday LOC | Official Docs |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| SQLAlchemy 2 | Tuned (ranked) | **1** | **80.2M** (22.5M + 57.7M) | 673.1 KiB | 5.00 ms | — | — |
| SQLAlchemy 2 | Everyday ORM | 24 | **7.66B** (3.85B + 3.81B) | 110.55 MiB | 498.1 ms | 18 | [Docs](https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#select-in-loading) |
| Django ORM | Tuned (ranked) | **4** | **208.7M** (100.7M + 108.0M) | 1.22 MiB | 13.71 ms | — | — |
| Django ORM | Everyday ORM | 3 | **8.14B** (5.90B + 2.24B) | 73.20 MiB | 694.0 ms | 24 | [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#prefetch-related) |

<details class="contender" data-label="SQLAlchemy 2 (everyday)" markdown="1">
<summary>SQLAlchemy 2 — Everyday ORM (18 LOC)</summary>

selectinload(Guest.bookings).selectinload(Booking.charges) sliced [:3] in Python · [`everyday_sa.py`](../../bench/adapters/everyday_sa.py) · [Docs](https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#select-in-loading)

```python title="bench/adapters/everyday_sa.py"
async def query_nested_top_n_everyday(self, limit: int) -> Sequence[Any]:
    assert self._session_factory is not None
    stmt = (
        select(SaGuest)
        .options(selectinload(SaGuest.bookings).selectinload(SaBooking.charges))
        .order_by(SaGuest.guest_id.asc())
    )
    async with self._session_factory() as s:
        guests = (await s.execute(stmt)).scalars().all()
    return [
        _EvTopGuest(
            guest_id=g.guest_id,
            first_name=g.first_name,
            last_name=g.last_name,
            bookings=sorted(g.bookings, key=lambda b: b.booking_id, reverse=True)[:limit],
        )
        for g in guests
    ]
```

</details>
<details class="contender" data-label="Django ORM (everyday)" markdown="1">
<summary>Django ORM — Everyday ORM (24 LOC)</summary>

Guest.objects.prefetch_related('bookings__charges') sliced [:3] in Python · [`everyday_django.py`](../../bench/adapters/everyday_django.py) · [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#prefetch-related)

```python title="bench/adapters/everyday_django.py"
async def query_nested_top_n_everyday(self, limit: int) -> Sequence[Any]:
    _, _, _, dj_guest, _, _, _, _ = build_django_stay_models()
    guests = list(
        dj_guest.objects.order_by("guest_id").prefetch_related("bookings__charge_rows")
    )
    return [
        _EvDjTopGuest(
            guest_id=g.guest_id,
            first_name=g.first_name,
            last_name=g.last_name,
            bookings=[
                _EvDjTopBooking(
                    booking_id=b.booking_id,
                    reference_code=b.reference_code,
                    nights=b.nights,
                    charges=sorted(b.charge_rows.all(), key=lambda c: c.charge_id),
                )
                for b in sorted(g.bookings.all(), key=lambda bk: bk.booking_id, reverse=True)[
                    :limit
                ]
            ],
        )
        for g in guests
    ]
```

</details>
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_top_n -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 10 · Nested JSON API](nested-json-api.md) | [11 · Binary COPY →](copy-ingest.md) |
<!-- /dorm:nav -->
