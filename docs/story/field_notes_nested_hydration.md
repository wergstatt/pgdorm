# One Trip Through Seven Tables

<!-- dorm:hero -->
**Queries, Joins & Hydration** · 🕛 Post-Launch · 15:40 · ⏱ 8 min read · 🥜🥜🥜🥜◌

`Select.include()` · `Select.into()` · `LEFT JOIN SubDto | None` · `pool.json()` · `__slots__`

▶ Run it yourself: [`examples/nested_hydration_and_graphs.py`](../../examples/nested_hydration_and_graphs.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 15:40. The lobby concierge wants a single Stay Board showing every booking's guest, dormitory, region, assigned room, folio charges, and payments.*
>
> **👩‍💻 Maya (neutral):** I can write a five-table `JOIN` for the scalar chain — `Booking -> Guest`, `Dormitory -> Region`, `RoomAssignment -> Room` — but I don't want to hand-slice a 12-column flat tuple in Python, and I definitely don't want a Cartesian blowup when I add `Charge[]` and `Payment[]`.
>
> **🦛 Otis (smug):** Two tools, zero magic. Use explicit nested `Select.into(ConciergeStayCard)` for 1:1 / N:1 chains in **1 RTT**, add 1:N & M:N lateral `Select.include(...)` to hydrate nested child collections straight into a `BaseModel` or `@dataclass` in **1 RTT** — and `pool.json()` when the client just wants JSON.

## Explicit nested graphs vs. hidden auto-joins

Hiding multi-table loading behind `selectinload()` / `joinedload()` metadata on the model class makes it easy to trigger N+1 queries or accidental 4-table joins far from the call site.

`pgdorm` keeps **every join explicit in the query**, and lets you project the result directly into a nested dataclass tree with `.into(ConciergeStayCard)`:

- **Multi-hop `JOIN ... USING` & `via=`**: `Booking -> Guest`, `Booking -> Dormitory -> Region`, and `Booking -> RoomAssignment -> Room` are written right in the `Select` pipeline (`JoinLintError` catches ambiguous FKs at build time).
- **NULL-safe `LEFT JOIN` sub-DTOs**: `room: RoomCard | None` and `region: RegionCard | None` automatically become `None` when the outer-joined side has no matching row.
- **Single-RTT 1:N, M:N & multi-level collections (`Select.include(...)`)**: Attach 1:N child lists (`.include(pgd.include(Payment, alias="payments"))`), M:N collections (`.include(pgd.include(Guest, through=BookingGuest, alias="companions"))`), and arbitrary nested subtrees (`pgd.include(Dormitory).include(pgd.include(Room))`) via decorrelated materialized CTEs, single-probe `= ANY (ARRAY (...))` joins, and native binary `array_agg(...)` — zero Cartesian row multiplication, hydrated directly into nested `@dataclass` or `pydantic.BaseModel` DTOs in **1 RTT**.
- **Embedded `pgd.Table` & `pgd.TypeTable` fields**: You can also embed full `pgd.Table` (regular, STI polymorphic, or repeated `Table.alias(...)`) and `pgd.TypeTable` fields directly inside `@dataclass`, `NamedTuple`, or `pydantic.BaseModel` DTOs at any depth — `pgdorm` hydrates each table slice via pre-bound `__slots__` setters in the same 1 RTT while omitting unused bridge tables from `SELECT` (see [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md)).
- **Pre-bound `__slots__` hydration**: `ConciergeStayCard` and all nested cards are `frozen=True, slots=True` dataclasses with zero `__dict__` overhead, hydrated in **1 RTT**.

---

## 1. Multi-hop `Select.into(NestedDto)` in 1 RTT

<!-- dorm:code nested_hydration_and_graphs#nested_into_multi_hop_board -->
```python title="examples/nested_hydration_and_graphs.py · nested_into_multi_hop_board" hl_lines="22"
async def nested_into_multi_hop_board(pool: pgd.Pool) -> None:
    # Explicit multi-hop JOIN + LEFT JOIN hydrated into nested __slots__ dataclasses in 1 RTT.
    # Zero implicit auto-joins, zero global state, and NULL-safe SubDto | None handling.
    async with pool.trace() as tr:
        cards = await pool.all(
            pgd.select(Booking)
            .join(Guest, via=Booking.primary_guest_id)
            .join(Dormitory)
            .join(Region, kind=pgd.enums.JoinKind.LEFT)
            .join(RoomAssignment, kind=pgd.enums.JoinKind.LEFT)
            .join(Room, via=RoomAssignment.room_id, kind=pgd.enums.JoinKind.LEFT)
            .order_by(Booking.reference_code.asc())
            .into(ConciergeStayCard)
        )
    has_dict = any(hasattr(c, "__dict__") or hasattr(c.guest, "__dict__") for c in cards)
    summary = ", ".join(
        f"{c.reference_code}({c.guest.full_name.split()[0]}@{c.dormitory.code}/"
        f"rm={c.room.number if c.room else 'none'})"
        for c in cards
    )
    print(f"board ({tr.rtts} RTT, __dict__={has_dict}): {summary}")
    # => board (1 RTT, __dict__=False): FN-NH-001(Jumbo@LIS/rm=304), FN-NH-002(Pip@LIS/rm=none)
```
<!-- /dorm:code -->

**What just happened**

- One single `SELECT` fetched `Booking`, `Guest`, `Dormitory`, `Region` (`LEFT JOIN`), `RoomAssignment` (`LEFT JOIN`), and `Room` (`LEFT JOIN`) in **1 RTT**.
- `FN-NH-001` hydrated `room=RoomCard(number='304')`; `FN-NH-002` (not yet assigned a room) cleanly hydrated `room=None`.
- Every hydrated card is a bare `__slots__` value (`__dict__=False`) with zero global state or Identity Map tracking.

---

## 2. Avoiding the `M × N` Cartesian trap with `Select.include()` and `pool.json()`

> [!WARNING]
> **🦒 Gerald's plan: Joining two 1:N child tables in one `SELECT`**
>
> Joining `Booking -> Charge` (3 rows) **and** `Booking -> Payment` (2 rows) in the same `SELECT` multiplies them into `3 × 2 = 6` rows for a single booking! At 50 charges and 20 payments, one booking explodes into 1,000 duplicate wire rows.

Instead, `Select.include()` decorrelates each independent child collection (`Charge` and `Payment`) into its own grouped `LEFT JOIN` over a materialized parent CTE (`WHERE fk = ANY (ARRAY (...)) GROUP BY fk`) with native binary columnar `array_agg(...)` in **1 RTT** — constant SQL shape, single index probe per child table, zero Cartesian duplication. And when an API endpoint only needs JSON, `pool.json()` serializes directly inside PostgreSQL in **1 RTT**:

<!-- dorm:code nested_hydration_and_graphs#include_vs_cartesian_trap -->
```python title="examples/nested_hydration_and_graphs.py · include_vs_cartesian_trap" hl_lines="11 26 44"
async def include_vs_cartesian_trap(pool: pgd.Pool) -> None:
    # 1. Naive multi-1:N JOIN multiplies M charges x N payments (3 x 2 = 6 rows for 1 booking!).
    naive_rows = await pool.all(
        pgd.select(Booking)
        .join(Charge)
        .join(Payment)
        .columns(Booking.reference_code, Charge.charge_id, Payment.payment_id)
        .where(Booking.reference_code == "FN-NH-001")
    )
    print(f"naive multi-1:N JOIN rows={len(naive_rows)} (3 charges x 2 payments Cartesian trap)")
    # => naive multi-1:N JOIN rows=6 (3 charges x 2 payments Cartesian trap)

    # 2. Select.include() decorrelates sibling 1:N children via CTE + columnar array_agg in 1 RTT.
    async with pool.trace() as tr:
        folios = await pool.all(
            pgd.select(Booking)
            .include(pgd.include(Charge, alias="charges", order_by=(Charge.charge_id.asc(),)))
            .include(pgd.include(Payment, alias="payments", order_by=(Payment.payment_id.asc(),)))
            .order_by(Booking.reference_code.asc())
            .into(BookingWithFolio)
        )
    counts = ", ".join(
        f"{b.reference_code}(c={len(b.charges)},p={len(b.payments)})" for b in folios
    )
    print(f"include ({tr.rtts} RTT, {tr.statement_count} stmt): {counts}")
    # => include (1 RTT, 1 stmt): FN-NH-001(c=3,p=2), FN-NH-002(c=1,p=0)

    # 3. Nest pgd.include() arbitrarily deep and serialize straight in PostgreSQL via pool.json().
    async with pool.trace() as tr_json:
        payload = await pool.json(
            pgd.select(Region)
            .include(
                pgd.include(Dormitory, alias="dormitories", order_by=Dormitory.code.asc()).include(
                    pgd.include(Booking, alias="bookings", order_by=Booking.reference_code.asc())
                )
            )
            .order_by(Region.code.asc())
            .into(RegionPortfolio)
        )
    tree = json.loads(payload)
    dorm_json = tree[0]["dormitories"][0]
    refs = [b["reference_code"] for b in dorm_json["bookings"]]
    print(f"pool.json ({tr_json.rtts} RTT): {tree[0]['code']} -> {dorm_json['code']} ({refs})")
    # => pool.json (1 RTT): IBE -> LIS (['FN-NH-001', 'FN-NH-002'])
```
<!-- /dorm:code -->

---

## 3. Single-RTT 1:N & M:N collections with `Select.include(...)`

When you want **1:1 joins plus 1:N and M:N child collections in a single round trip** — hydrated directly into a nested `pydantic.BaseModel` or `@dataclass` response — use `Select.include(...)`. `pgdorm` auto-resolves the child FK (and M:N `through=` bridge table), decorrelates each collection via `WITH _pgd_inc_base AS MATERIALIZED` + `LEFT JOIN (... WHERE fk = ANY (ARRAY (...)) GROUP BY fk)` with native binary columnar `array_agg(...)` (wrapping array columns in `ROW(...)` and using `LATERAL` for bounded `limit=` or custom `on=` includes) so sibling lists never multiply parent rows, and hydrates every child element (including STI polymorphic subclasses and `secret=True` redaction) directly from binary wire buffers via pre-bound slot setters and trusted Pydantic DTO constructors:

<!-- dorm:code cookbook_fastapi_nested_endpoints#BOOKING_QUERY -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · BOOKING_QUERY"
# One constant 1-RTT graph combining 1:1 joins with 1:N (`Payment`) and M:N (`Guest` via
# `BookingGuest`) `.include(...)` decorrelated collections without parent row multiplication.
BOOKING_QUERY = (
    pgd.select(Booking)
    .join(Dormitory)
    .join(LeadGuest, via=Booking.primary_guest_id)
    .left_join(RoomAssignment)
    .left_join(Room, via=RoomAssignment.room_id)
    .include(
        pgd.include(
            Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc()
        )
    )
    .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
    .order_by(Booking.reference_code.asc())
)
```
<!-- /dorm:code -->

<!-- dorm:code cookbook_fastapi_nested_endpoints#BookingDetail -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · BookingDetail"
class BookingDetail(BaseModel):
    booking: Booking
    dormitory: Dormitory
    lead: Guest
    room: Room | None
    companions: list[Guest]
    payments: list[Payment]

    @computed_field
    @property
    def nights(self) -> int:
        assert self.booking.stay.lower is not None and self.booking.stay.upper is not None
        return (self.booking.stay.upper - self.booking.stay.lower).days
```
<!-- /dorm:code -->

Pass `BOOKING_QUERY.into(BookingDetail)` to `pool.all(...)` for **1-RTT** nested Pydantic hydration (or swap `BookingDetail` for a `@dataclass(frozen=True, slots=True)` when you don't need Pydantic validation — see [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md) and [Chapter 9 · The Endless Guest List](09_keyset_pagination_plans.md)).

- **Use `Select.include(...)` + `.into(BaseModel | dataclass)`** when you want a complete nested graph in **1 RTT** with zero Cartesian blowup.
- **Use `pool.pipeline()`** with `= ANY($1)` when you want independent query plans or separate streaming result sets for very wide or high-cardinality child tables.

---

## What PostgreSQL actually received

<!-- dorm:wire nested_hydration_and_graphs -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 4 statements in 4 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT booking.booking_id, booking.reference_code, guest.guest_id, guest.full_name, dormitory.dormitory_id, dormitory.code, dormitory.city, region.region_id, region.name, room.room_id, room.number
FROM desk.booking
JOIN desk.guest ON booking.primary_guest_id = guest.guest_id
JOIN core.dormitory USING (dormitory_id)
LEFT JOIN core.region USING (region_id)
LEFT JOIN desk.room_assignment USING (booking_id)
LEFT JOIN ops.room USING (room_id)
ORDER BY booking.reference_code ASC;
-- → 2 rows

-- ── round trip 2 ──
SELECT booking.reference_code, charge.charge_id, payment.payment_id
FROM desk.booking
JOIN desk.charge USING (booking_id)
JOIN desk.payment USING (booking_id)
WHERE booking.reference_code = $1;
-- → 6 rows

-- ── round trip 3 ──
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT booking_id AS _c0, reference_code AS _c1
  FROM desk.booking
)
SELECT _pgd_inc_base._c0, _pgd_inc_base._c1, _inc_charges._a0, _inc_charges._a1, _inc_payments._a0, _inc_payments._a1
FROM _pgd_inc_base
LEFT JOIN (
  SELECT charge.booking_id AS _k0, array_agg(charge.charge_id ORDER BY charge.charge_id ASC) AS _a0, array_agg(charge.amount ORDER BY charge.charge_id ASC) AS _a1
  FROM desk.charge AS charge
  WHERE charge.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY charge.booking_id
) AS _inc_charges ON _inc_charges._k0 = _pgd_inc_base._c0
LEFT JOIN (
  SELECT payment.booking_id AS _k0, array_agg(payment.payment_id ORDER BY payment.payment_id ASC) AS _a0, array_agg(payment.amount ORDER BY payment.payment_id ASC) AS _a1
  FROM desk.payment AS payment
  WHERE payment.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY payment.booking_id
) AS _inc_payments ON _inc_payments._k0 = _pgd_inc_base._c0
ORDER BY _pgd_inc_base._c1 ASC;
-- → 2 rows

-- ── round trip 4 ──
WITH _p AS MATERIALIZED (
  SELECT code AS _c0, region_id AS _c1
  FROM core.region
),
_c0_r AS MATERIALIZED (
  SELECT dormitory.region_id AS _pk0, dormitory.code AS _s0, dormitory.dormitory_id AS _x1
  FROM core.dormitory AS dormitory
  WHERE dormitory.region_id = ANY (ARRAY (
    SELECT _p._c1
    FROM _p
  ))
),
_c0_0_r AS MATERIALIZED (
  SELECT booking.dormitory_id AS _pk0, booking.reference_code AS _s0
  FROM desk.booking AS booking
  WHERE booking.dormitory_id = ANY (ARRAY (
    SELECT DISTINCT _c0_r._x1
    FROM _c0_r
  ))
),
_c0_0_a AS (
  SELECT _c0_0_r._pk0 AS _k0, json_agg(json_build_object('reference_code', _c0_0_r._s0) ORDER BY _c0_0_r._s0 ASC) AS items
  FROM _c0_0_r
  GROUP BY _c0_0_r._pk0
),
_c0_a AS (
  SELECT _c0_r._pk0 AS _k0, json_agg(json_build_object('code', _c0_r._s0, 'bookings', coalesce(_c0_0_a.items, '[]'::json)) ORDER BY _c0_r._s0 ASC) AS items
  FROM _c0_r
  LEFT JOIN _c0_0_a ON _c0_0_a._k0 = _c0_r._x1
  GROUP BY _c0_r._pk0
)
SELECT coalesce(json_agg(json_build_object('code', _p._c0, 'dormitories', coalesce(_c0_a.items, '[]'::json)) ORDER BY _p._c0 ASC), '[]'::json)
FROM _p
LEFT JOIN _c0_a ON _c0_a._k0 = _p._c1;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Hydrated a 6-table `JOIN` + `LEFT JOIN` chain into nested `__slots__` dataclasses via `Select.into(ConciergeStayCard)` in **1 RTT**
> - [x] Handled missing `LEFT JOIN` rows cleanly as `RoomCard | None`
> - [x] Demonstrated the `3 × 2 = 6` multi-1:N Cartesian trap and eliminated it with 1-RTT decorrelated columnar `Select.include(...)` into nested `BaseModel` / `@dataclass` DTOs
> - [x] Streamed a pre-serialized JSON array directly from PostgreSQL with `pool.json()` in **1 RTT**

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/docs/test_field_notes_hydration.py`](../../tests/integration/docs/test_field_notes_hydration.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Schema Guardrails & UniqueNulls](field_notes_schema_guardrails.md) | [Wire Hydration & JSON Modes →](field_notes_wire_and_json.md) |
<!-- /dorm:nav -->
