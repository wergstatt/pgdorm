# 10 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` compiles declarative `Select.include().into()` directly into a decorrelated CTE JSON aggregation (`JsonMode.SERVER` default) via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration (`JsonMode.CLIENT` available as explicit opt-in). Hand-authored SQLAlchemy Core `AUTOCOMMIT` `func.json_agg` CTEs (`SQLDataclass`, `SQLModel`, `SQLAlchemy 2`) also complete in **1 RTT** (`44.2M–44.5M` total instr vs `pgdorm`'s `49.6M`, and `Django ORM`'s `95.7M`), while `pgdorm` achieves the **lowest Peak Python heap (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->269.1 KiB<!-- /dorm:benchval -->` vs `543.3 KiB–3.32 MiB`)** and retires **1.6×–2.2× fewer total instructions** than prefetch+encode peers (`Iceaxe`, `Oxyde`).

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **44.4M** (1.6M + 42.8M) | 789.2 KiB | **1** | 2.94 ms | 4.20 ms |
| **pgdorm** | **49.7M** (2.0M + 47.7M) | 269.1 KiB | **1** | 3.44 ms | 4.64 ms |
| SQLDataclass | **72.8M** (1.4M + 71.5M) | 784.0 KiB | **1** | 3.19 ms | 4.32 ms |
| SQLAlchemy 2 | **78.1M** (1.6M + 76.5M) | 789.6 KiB | **1** | 3.08 ms | 4.41 ms |
| Django ORM | **95.8M** (9.2M + 86.6M) | 543.6 KiB | **1** | 6.22 ms | 8.56 ms |
| Oxyde | **159.9M** (92.0M + 67.9M) | 3.32 MiB | **4** | 0.77 ms | 8.69 ms |
| Iceaxe | **187.8M** (65.6M + 122.3M) | 2.58 MiB | **2** | 1.19 ms | 7.50 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Best practice: Decorrelated CTE `Select.include().into()` + `pool.json()` (`JsonMode.SERVER` default)**
>
> Passing declarative `Select.include(...).into(Dto)` directly to `pool.json()` defaults to **`JsonMode.SERVER`**, compiling a decorrelated materialized CTE (`WITH _p AS MATERIALIZED (...), _c0 AS (SELECT fk, json_agg(json_build_object(...) ORDER BY ...) ...) SELECT coalesce(json_agg(json_build_object(...)), '[]'::json) FROM _p LEFT JOIN _c0 ...`) that keeps **1 RTT** and minimal Python heap (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->269.1 KiB<!-- /dorm:benchval -->`) without N+1 queries or Cartesian blowup. Pass `mode=pgd.enums.JsonMode.CLIENT` explicitly whenever you want client-side serialization from binary wire arrays.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday nested_json_api -->
All rankings and charts above use each peer's **hand-tuned** zero-raw-SQL adapter. Below is how the same workload behaves using the **official-docs everyday ORM path** (shown for context only; never used in headlines or mosaic scores).

| Peer | Variant | RTTs | Instr (Client + PG) | Peak Py | ms (med) | Everyday LOC | Official Docs |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| SQLAlchemy 2 | Tuned (ranked) | **1** | **78.1M** (1.6M + 76.5M) | 789.6 KiB | 4.41 ms | — | — |
| SQLAlchemy 2 | Everyday ORM | 4 | **191.9M** (165.7M + 26.2M) | 5.07 MiB | 16.05 ms | 29 | [Docs](https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#select-in-loading) |
| Django ORM | Tuned (ranked) | **1** | **95.8M** (9.2M + 86.6M) | 543.6 KiB | 8.56 ms | — | — |
| Django ORM | Everyday ORM | 2 | **206.3M** (190.6M + 15.7M) | 3.15 MiB | 14.70 ms | 24 | [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#prefetch-related) |

<details class="contender" data-label="SQLAlchemy 2 (everyday)" markdown="1">
<summary>SQLAlchemy 2 — Everyday ORM (29 LOC)</summary>

selectinload(Booking.charges) + Python JSON serialization · [`everyday_sa.py`](../../bench/adapters/everyday_sa.py) · [Docs](https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#select-in-loading)

```python title="bench/adapters/everyday_sa.py"
async def nested_json_bookings_everyday(self) -> bytes:
    assert self._session_factory is not None
    stmt = (
        select(self._booking_cls)
        .options(selectinload(self._booking_cls.charges))
        .order_by(self._booking_cls.checkout_booking_id.asc())
    )
    async with self._session_factory() as s:
        rows = (await s.execute(stmt)).scalars().all()
    data = [
        {
            "checkout_booking_id": b.checkout_booking_id,
            "reference_code": b.reference_code,
            "guest_name": b.guest_name,
            "nights": b.nights,
            "total_eur": str(b.total_eur),
            "charges": [
                {
                    "checkout_charge_id": c.checkout_charge_id,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": str(c.unit_price),
                }
                for c in sorted(b.charges, key=lambda ch: ch.checkout_charge_id)
            ],
        }
        for b in rows
    ]
    return json.dumps(data, separators=(",", ":")).encode("utf-8")
```

</details>
<details class="contender" data-label="Django ORM (everyday)" markdown="1">
<summary>Django ORM — Everyday ORM (24 LOC)</summary>

Booking.objects.prefetch_related('charges') + Python JSON serialization · [`everyday_django.py`](../../bench/adapters/everyday_django.py) · [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#prefetch-related)

```python title="bench/adapters/everyday_django.py"
async def nested_json_bookings_everyday(self) -> bytes:
    rows = list(
        self._Booking.objects.prefetch_related("charges").order_by("checkout_booking_id")
    )
    data = [
        {
            "checkout_booking_id": b.checkout_booking_id,
            "reference_code": b.reference_code,
            "guest_name": b.guest_name,
            "nights": b.nights,
            "total_eur": str(b.total_eur),
            "charges": [
                {
                    "checkout_charge_id": c.checkout_charge_id,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": str(c.unit_price),
                }
                for c in sorted(b.charges.all(), key=lambda ch: ch.checkout_charge_id)
            ],
        }
        for b in rows
    ]
    return json.dumps(data, separators=(",", ":")).encode("utf-8")
```

</details>
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_json_api -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 9 · DISTINCT ON Latest](distinct-on-latest.md) | [20 · Nested Top-N →](nested-top-n.md) |
<!-- /dorm:nav -->
