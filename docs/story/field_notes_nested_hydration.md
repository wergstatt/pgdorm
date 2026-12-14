# Field Note 3 — One Trip Through Seven Tables

<!-- dorm:hero -->
**Field Notes · Design & Internals** · 🕛 Post-Launch · 15:40 · ⏱ 8 min read · 🥜🥜🥜🥜◌

`Select.into()` · `LEFT JOIN SubDto | None` · `split_load()` · `pool.json()` · `__slots__`

▶ Run it yourself: [`examples/nested_hydration_and_graphs.py`](../../examples/nested_hydration_and_graphs.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 15:40. The lobby concierge wants a single Stay Board showing every booking's guest, dormitory, region, assigned room, folio charges, and payments.*
>
> **👩‍💻 Maya (neutral):** I can write a five-table `JOIN` for the scalar chain — `Booking -> Guest`, `Dormitory -> Region`, `RoomAssignment -> Room` — but I don't want to hand-slice a 12-column flat tuple in Python, and I definitely don't want a Cartesian blowup when I add `Charge[]` and `Payment[]`.
>
> **🦀 Ferris (smug):** Three tools, zero magic. Use explicit nested `Select.into(ConciergeStayCard)` for 1:1 / N:1 chains in **1 RTT**, add 1:N & M:N lateral `Select.include(...)` to hydrate nested child collections straight into a `BaseModel` or `@dataclass` in **1 RTT**, or pair with `pool.split_load()` for huge independent child lists in **2 RTTs** — and `pool.json()` when the client just wants JSON.

## Explicit nested graphs vs. hidden auto-joins

Many ORMs hide multi-table loading behind `selectinload()` / `joinedload()` metadata on the model class. That makes it easy to trigger N+1 queries or accidental 4-table joins far from the call site.

`pgdorm` keeps **every join explicit in the query**, and lets you project the result directly into a nested dataclass tree with `.into(ConciergeStayCard)`:

- **Multi-hop `JOIN ... USING` & `via=`**: `Booking -> Guest`, `Booking -> Dormitory -> Region`, and `Booking -> RoomAssignment -> Room` are written right in the `Select` pipeline (`JoinLintError` catches ambiguous FKs at build time).
- **NULL-safe `LEFT JOIN` sub-DTOs**: `room: RoomCard | None` and `region: RegionCard | None` automatically become `None` when the outer-joined side has no matching row.
- **Single-RTT 1:N & M:N collections (`Select.include(...)`)**: Attach 1:N child lists (`.include(Payment, alias="payments")`) and M:N collections (`.include(Guest, through=BookingGuest, alias="companions")`) via lateral positional `jsonb_agg(jsonb_build_array(...))` — zero Cartesian row multiplication, hydrated directly into nested `@dataclass` or `pydantic.BaseModel` DTOs in **1 RTT**.
- **Embedded `pg.Table` & `pg.TypeTable` fields**: You can also embed full `pg.Table` (regular, STI polymorphic, CTI subtype, or repeated `Table.alias(...)`) and `pg.TypeTable` fields directly inside `@dataclass`, `NamedTuple`, or `pydantic.BaseModel` DTOs at any depth — Rust hydrates each table slice via `TableHydrationPlan` in the same 1 RTT while omitting unused bridge tables from `SELECT` (see [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md)).
- **Rust-side `__slots__` hydration**: `ConciergeStayCard` and all nested cards are `frozen=True, slots=True` dataclasses with zero `__dict__` overhead, hydrated in **1 RTT**.

---

## 1. Multi-hop `Select.into(NestedDto)` in 1 RTT

<!-- dorm:code nested_hydration_and_graphs#nested_into_multi_hop_board -->
```python title="examples/nested_hydration_and_graphs.py · nested_into_multi_hop_board" hl_lines="22"
async def nested_into_multi_hop_board(pool: pg.Pool) -> None:
    # Explicit multi-hop JOIN + LEFT JOIN hydrated into nested __slots__ dataclasses in 1 RTT.
    # Zero implicit auto-joins, zero global state, and NULL-safe SubDto | None handling.
    async with pool.trace() as tr:
        cards = await pool.all(
            pg.select(Booking)
            .join(Guest, via=Booking.primary_guest_id)
            .join(Dormitory)
            .join(Region, kind=pg.enums.JoinKind.LEFT)
            .join(RoomAssignment, kind=pg.enums.JoinKind.LEFT)
            .join(Room, via=RoomAssignment.room_id, kind=pg.enums.JoinKind.LEFT)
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

## 2. Avoiding the `M × N` Cartesian trap with `split_load()` and `pool.json()`

> [!WARNING]
> **🐼 The Panda's plan: Joining two 1:N child tables in one `SELECT`**
>
> Joining `Booking -> Charge` (3 rows) **and** `Booking -> Payment` (2 rows) in the same `SELECT` multiplies them into `3 × 2 = 6` rows for a single booking! At 50 charges and 20 payments, one booking explodes into 1,000 duplicate wire rows.

Instead, `pool.split_load()` fetches the parent bookings in RTT 1 and pipelines independent `= ANY($1)` child queries for `Charge` and `Payment` in RTT 2 (**2 RTTs total**, constant SQL shape, zero Cartesian duplication). And when an API endpoint only needs JSON, `pool.json()` serializes directly inside PostgreSQL in **1 RTT**:

<!-- dorm:code nested_hydration_and_graphs#split_load_vs_cartesian_trap -->
```python title="examples/nested_hydration_and_graphs.py · split_load_vs_cartesian_trap" hl_lines="11 39 49"
async def split_load_vs_cartesian_trap(pool: pg.Pool) -> None:
    # 1. Naive multi-1:N JOIN multiplies M charges x N payments (3 x 2 = 6 rows for 1 booking!).
    naive_rows = await pool.all(
        pg.select(Booking)
        .join(Charge)
        .join(Payment)
        .columns(Booking.reference_code, Charge.charge_id, Payment.payment_id)
        .where(Booking.reference_code == "FN-NH-001")
    )
    print(f"naive multi-1:N JOIN rows={len(naive_rows)} (3 charges x 2 payments Cartesian trap)")
    # => naive multi-1:N JOIN rows=6 (3 charges x 2 payments Cartesian trap)

    # 2. pool.split_load() fetches parents, then pipelines child = ANY($1) queries in 2 RTTs.
    charges_rel = pg.SplitRelation(
        name="charges",
        child_table=Charge,
        child_fk=Charge.booking_id,
        parent_key=Booking.booking_id,
        order_by=(Charge.charge_id.asc(),),
    )
    payments_rel = pg.SplitRelation(
        name="payments",
        child_table=Payment,
        child_fk=Payment.booking_id,
        parent_key=Booking.booking_id,
        order_by=(Payment.payment_id.asc(),),
    )
    async with pool.trace() as tr:
        bundle = await pool.split_load(
            pg.select(Booking).order_by(Booking.reference_code.asc()),
            relations=(charges_rel, payments_rel),
        )
    counts = ", ".join(
        f"{b.reference_code}(c={len(bundle.for_parent(charges_rel, b.booking_id))},"
        f"p={len(bundle.for_parent(payments_rel, b.booking_id))})"
        for b in bundle.parents
    )
    print(f"split_load ({tr.rtts} RTTs, {tr.statement_count} stmts): {counts}")
    # => split_load (2 RTTs, 5 stmts): FN-NH-001(c=3,p=2), FN-NH-002(c=1,p=0)

    # 3. For API endpoints returning JSON directly, pool.json() serializes in PostgreSQL (1 RTT).
    async with pool.trace() as tr_json:
        payload = await pool.json(
            pg.select(Booking)
            .columns(Booking.reference_code)
            .order_by(Booking.reference_code.asc())
        )
    print(f"pool.json ({tr_json.rtts} RTT): {payload.decode()}")
    # => pool.json (1 RTT): [{"reference_code":"FN-NH-001"},{"reference_code":"FN-NH-002"}]
```
<!-- /dorm:code -->

---

## 3. Single-RTT 1:N & M:N collections with `Select.include(...)`

When you want **1:1 joins plus 1:N and M:N child collections in a single round trip** — hydrated directly into a nested `pydantic.BaseModel` or `@dataclass` response — use `Select.include(...)`. `pgdorm` auto-resolves the child FK (and M:N `through=` bridge table), compiles each collection into an isolated `LEFT JOIN LATERAL` `jsonb_agg(jsonb_build_array(...))` subquery so sibling lists never multiply parent rows, and hydrates every child element (including STI polymorphic subclasses and `secret=True` redaction) in Rust:

<!-- dorm:code cookbook_fastapi_nested_endpoints#BOOKING_QUERY -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · BOOKING_QUERY"
# One constant 1-RTT graph combining 1:1 joins with 1:N (`Payment`) and M:N (`Guest` via
# `BookingGuest`) `.include(...)` lateral collections without parent row multiplication.
BOOKING_QUERY = (
    pg.select(Booking)
    .join(Dormitory)
    .join(LeadGuest, via=Booking.primary_guest_id)
    .left_join(RoomAssignment)
    .left_join(Room, via=RoomAssignment.room_id)
    .include(Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc())
    .include(Payment, alias="payments", order_by=Payment.payment_id.asc())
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

- **Use `Select.include(...)` + `.into(BaseModel | dataclass)`** when you want a complete nested graph in **1 RTT** with bounded per-parent child lists (typical API endpoints and detail cards).
- **Use `pool.split_load()`** when a parent owns very wide or high-cardinality child tables and you want separate flat `= ANY($1)` binary-wire streams in **2 RTTs** without JSONB aggregation.

---

## What PostgreSQL actually received

<!-- dorm:wire nested_hydration_and_graphs -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 8 statements in 5 round trips (captured live on PostgreSQL)</summary>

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

-- ── round trip 3 · 2 statements pipelined ──
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at
FROM desk.booking
ORDER BY reference_code ASC;
-- → 2 rows

-- ── round trip 4 · 3 statements pipelined ──
SELECT charge_id, booking_id, charge_kind_type_id, description, quantity, unit_price, amount
FROM desk.charge
WHERE booking_id = ANY($1)
ORDER BY charge_id ASC;
-- → 4 rows
SELECT payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4, iban, voucher_code
FROM desk.payment
WHERE booking_id = ANY($1)
ORDER BY payment_id ASC;
-- → 2 rows
COMMIT;

-- ── round trip 5 ──
SELECT reference_code
FROM desk.booking
ORDER BY reference_code ASC;
-- → 2 rows
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Hydrated a 6-table `JOIN` + `LEFT JOIN` chain into nested `__slots__` dataclasses via `Select.into(ConciergeStayCard)` in **1 RTT**
> - [x] Handled missing `LEFT JOIN` rows cleanly as `RoomCard | None`
> - [x] Demonstrated the `3 × 2 = 6` multi-1:N Cartesian trap and eliminated it with 2-RTT `= ANY($1)` `pool.split_load()` and 1-RTT lateral `Select.include(...)` into nested `BaseModel` / `@dataclass` DTOs
> - [x] Streamed a pre-serialized JSON array directly from PostgreSQL with `pool.json()` in **1 RTT**

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/docs/test_field_notes_hydration.py`](../../tests/integration/docs/test_field_notes_hydration.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 2 · TypeTable vs. ENUM Evolution](field_notes_type_tables_and_enums.md) | [4 · Legacy Assimilation →](field_notes_legacy_assimilation.md) |
<!-- /dorm:nav -->
