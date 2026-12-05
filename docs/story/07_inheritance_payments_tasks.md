# Chapter 7 — Payments & Chores

<!-- dorm:hero -->
**Act II · Chapter 7** · 🕛 Week 2 · Saturday 09:30 · ⏱ 13 min read · 🥜🥜🥜◌◌

`discriminator()` · `single-table inheritance` · `class-table inheritance` · `polymorphic loads`

▶ Run it yourself: [`examples/212_inheritance_payments_tasks.py`](../../examples/212_inheritance_payments_tasks.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=closet -->
> *Week 2, Saturday 09:30. The supply closet is overflowing with card receipts, IBAN slips, peanut vouchers, and a bent steel bunk ladder.*
>
> **👩‍💻 Maya (neutral):** Card payments need `card_last4`, bank transfers need an `iban`, vouchers need a `voucher_code`. Meanwhile cleaning tasks track towels and peanuts, while maintenance tracks welders and parts.
>
> **🐼 Panda (smug):** Easy! Add a `kind TEXT` column with `"card"`, `"Card"`, or `"CARD"`, make every subtype column nullable, and hope nobody inserts a `card` row with an `iban`!
>
> **🦀 Ferris (smug):** Or forbid string discriminators completely and let PostgreSQL enforce which columns belong to which variant.

## The mission

Real domains are full of "one of several kinds" entities. PostgreSQL has two classic patterns, and Maya needs **both** in the right places:

1. **Single-Table Inheritance (STI)** for `Payment` (`CardPayment`, `BankTransfer`, `VoucherPayment`) — one fast table when variants only add one or two columns.
2. **Class-Table Inheritance (CTI, `joined=True`)** for `Task` (`CleaningTask`, `MaintenanceTask`) — a shared base table plus dedicated subtype tables when each kind has its own rich set of fields.
3. **Open CTI** for the room fixtures Maya installs: a `MudBath` is a `Bath` is a `RoomFixture` (three tables deep), and the same fixture may also be a `TrunkShower`, because nothing forces one kind per row.

Both use a **TypeTable integer discriminator** (`pg.discriminator(...)`) — never free-text strings.

> [!WARNING]
> **🐼 The Panda's plan**
>
> A `payment_type VARCHAR` discriminator plus twelve nullable columns with no constraints. Six months later, a bug writes `payment_type = 'credit_card'` with `voucher_code = 'FREE'` and `card_last4 = NULL`, and the nightly accounting job crashes at 02:00.

## 1. Choosing STI vs CTI

![Single-table inheritance on payment versus class-table inheritance across task, cleaning_task and maintenance_task](../assets/art/diagrams/inheritance.svg)

Look at how both hierarchies are declared in [`examples/schema/__init__.py`](../../examples/schema/__init__.py):

<!-- dorm:schema Payment, CardPayment, BankTransfer, VoucherPayment, Task, CleaningTask, MaintenanceTask -->
```python title="examples/schema/ · Payment, CardPayment, BankTransfer, VoucherPayment, Task, CleaningTask, MaintenanceTask"
class Payment(FrontDeskTable):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    payment_method_type_id: Col[PaymentMethodType] = pg.discriminator(PaymentMethodType)
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Money]
    paid_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class CardPayment(Payment, variant=PaymentMethodType.CARD):
    card_last4: Col[str]


class BankTransfer(Payment, variant=PaymentMethodType.TRANSFER):
    iban: Col[str]


class VoucherPayment(Payment, variant=PaymentMethodType.VOUCHER):
    voucher_code: Col[str]


class Task(HousekeepingTable):
    task_id: Col[int] = pg.pk(default=pg.identity())
    task_kind_type_id: Col[TaskKindType] = pg.discriminator(TaskKindType)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    summary: Col[str]
    claimed_by: Col[str | None] = pg.col(default=None)
    done: Col[bool] = pg.col(default=False)


class CleaningTask(Task, joined=True, variant=TaskKindType.CLEANING):
    extra_towels: Col[pg.Int2] = pg.col(default=2)
    peanut_refill_kg: Col[pg.Int2] = pg.col(default=5)


class MaintenanceTask(Task, joined=True, variant=TaskKindType.MAINTENANCE):
    requires_welder: Col[bool] = pg.col(default=False)
    parts_cost: Col[Money] = pg.col(default=Decimal("0.00"))
```
<!-- /dorm:schema -->

Notice that `pg.discriminator(PaymentMethodType)` references the `TypeTable` directly (emitting an `ON DELETE RESTRICT` FK), and each subclass passes `variant=PaymentMethodType.CARD` (an `IntEnum` member, never a raw string). Any foreign keys, unique constraints, or indexes declared on an STI variant (including `TypeTable` columns) are automatically propagated to the root table in PostgreSQL, and `pool.create_all(...)` deduplicates STI variants and sorts tables topologically.

## 2. Single-table payments with polymorphic hydration

<!-- dorm:code inheritance_payments_tasks#polymorphic_payments_sti -->
```python title="examples/212_inheritance_payments_tasks.py · polymorphic_payments_sti" hl_lines="48 53 63"
async def polymorphic_payments_sti(pool: pg.Pool, dorm: Dormitory, guest: Guest) -> None:
    booking = await pool.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                stay=pg.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 4)),
                reference_code="PAY-301",
            )
        )
        .returning(Booking)
    )

    # All three variants share one `payment` table guarded by an INT4 TypeTable discriminator
    # and auto-generated disjoint CHECK constraints (no string discriminators allowed).
    await pool.execute(
        pg.insert(CardPayment).values(
            CardPayment(
                booking_id=booking.booking_id,
                amount=Decimal("180.00"),
                card_last4="4242",
            )
        )
    )
    await pool.execute(
        pg.insert(BankTransfer).values(
            BankTransfer(
                booking_id=booking.booking_id,
                amount=Decimal("240.00"),
                iban="PT50000201231234567890154",
            )
        )
    )
    await pool.execute(
        pg.insert(VoucherPayment).values(
            VoucherPayment(
                booking_id=booking.booking_id,
                amount=Decimal("50.00"),
                voucher_code="PEANUT-VIP",
            )
        )
    )

    # Querying the root `Payment` hydrates exact Python subclasses polymorphically!
    all_payments = await pool.all(pg.select(Payment).order_by(Payment.payment_id.asc()))
    print("polymorphic types:", [type(p).__name__ for p in all_payments])
    # => polymorphic types: ['CardPayment', 'BankTransfer', 'VoucherPayment']

    # Querying a variant auto-injects `WHERE "payment_method_type_id" = $1`.
    cards = await pool.all(pg.select(CardPayment))
    print("card payments:", [(c.card_last4, str(c.amount)) for c in cards])
    # => card payments: [('4242', '180.00')]

    # Join against PaymentMethodType to expose human-readable lookup codes.
    summary = await pool.all(
        pg.select(Payment)
        .join(PaymentMethodType)
        .columns(PaymentMethodType.code, Payment.amount)
        .order_by(Payment.payment_id.asc())
    )
    print("payment ledger:", [(code, str(amt)) for code, amt in summary])
    # => payment ledger: [('card', '180.00'), ('transfer', '240.00'), ('voucher', '50.00')]
```
<!-- /dorm:code -->

**What just happened**

- `CardPayment`, `BankTransfer`, and `VoucherPayment` all live in the single `payment` table. pgdorm generates `CHECK` constraints guaranteeing that a `CARD` row has `card_last4 IS NOT NULL` while `iban` and `voucher_code` are `NULL` (and likewise for the other variants).
- `pg.select(Payment)` returns a heterogeneous Python list containing actual `CardPayment`, `BankTransfer`, and `VoucherPayment` instances — hydrated straight from the `payment_method_id` discriminator!
- `pg.select(CardPayment)` automatically injects `WHERE "payment_method_id" = $1`, so you never forget the discriminator filter.
- Joining `PaymentMethodType` lets reports print human-readable codes (`card`, `transfer`, `voucher`) backed by a real foreign key.

## 3. Class-table tasks with 1-RTT writable CTE inserts

When subtypes carry distinct columns and defaults (`extra_towels` and `peanut_refill_kg` vs `requires_welder` and `parts_cost`), `joined=True` puts shared columns in `task` and subtype columns in `cleaning_task` and `maintenance_task` sharing the same `task_id` primary key:

<!-- dorm:code inheritance_payments_tasks#joined_tasks_cti -->
```python title="examples/212_inheritance_payments_tasks.py · joined_tasks_cti" hl_lines="30 32 34 41 47 48"
async def joined_tasks_cti(pool: pg.Pool, rooms: list[Room]) -> None:
    # Class-table inheritance (`joined=True`) inserts into both `task` and the subtype table
    # atomically in 1 RTT via a writable CTE (`WITH _pgdorm_cti_0 AS (...) INSERT INTO ...`).
    async with pool.trace() as tr:
        clean = await pool.one(
            pg.insert(CleaningTask)
            .values(
                CleaningTask(
                    room_id=rooms[0].room_id,
                    summary="Restock bamboo pillows in 101",
                    extra_towels=4,
                    peanut_refill_kg=6,
                )
            )
            .returning(CleaningTask)
        )
        maint = await pool.one(
            pg.insert(MaintenanceTask)
            .values(
                MaintenanceTask(
                    room_id=rooms[3].room_id,
                    summary="Weld mammoth bunk ladder in 104",
                    requires_welder=True,
                    parts_cost=Decimal("145.50"),
                )
            )
            .returning(MaintenanceTask)
        )
    print(f"inserted 2 CTI tasks across 3 tables in {tr.rtts} RTTs")
    # => inserted 2 CTI tasks across 3 tables in 2 RTTs
    print(f"cleaning #{clean.task_id}: {clean.peanut_refill_kg}kg peanuts")
    # => cleaning #1: 6kg peanuts
    print(f"maintenance #{maint.task_id}: welder={maint.requires_welder} cost={maint.parts_cost}")
    # => maintenance #2: welder=True cost=145.50

    # Querying `MaintenanceTask` auto-joins `task` + `maintenance_task` and returns full models.
    welding = await pool.all(
        pg.select(MaintenanceTask).where(MaintenanceTask.requires_welder.is_true())
    )
    print("welding jobs:", [j.summary for j in welding])
    # => welding jobs: ['Weld mammoth bunk ladder in 104']

    # Querying base `Task` lists the unified work queue without touching subtype tables.
    queue = await pool.all(pg.select(Task).order_by(Task.task_id.asc()))
    for task in queue:
        print(f"queue [{task.task_kind_type_id.name}]: {task.summary}")
        # => queue [CLEANING]: Restock bamboo pillows in 101
        # => queue [MAINTENANCE]: Weld mammoth bunk ladder in 104
```
<!-- /dorm:code -->

**What just happened**

- Inserting a `CleaningTask` writes to **both** `task` and `cleaning_task` in **1 round trip** using a single PostgreSQL writable CTE (`WITH _pgdorm_cti_0 AS (INSERT INTO "task" ... RETURNING ...) INSERT INTO "cleaning_task" ...`). Two tasks across three tables = 2 RTTs total.
- `pg.select(MaintenanceTask)` automatically joins `task` and `maintenance_task` via `USING (task_id)` and returns fully typed `MaintenanceTask` objects.
- `pg.select(Task)` reads only the base `task` table — perfect for a unified housekeeping dashboard that doesn't need subtype details yet.
- Subtypes work in every position. `CleaningTask.alias("ct")` joins `task AS ct__task`, `pg.select(Room).join(CleaningTask)` follows `task.room_id`, and `pg.delete(CleaningTask)` deletes the `task` row so the cascade takes `cleaning_task` with it ([reference](../reference/queries-and-dml.md#select)).

Here is the actual writable CTE that PostgreSQL executed for `CleaningTask`:

<!-- dorm:sql inheritance_payments_tasks match="_pgdorm_cti_" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/inheritance_payments_tasks.sql
WITH _pgdorm_cti_0 AS (
  INSERT INTO task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO cleaning_task (task_id, task_kind_type_id, extra_towels, peanut_refill_kg)
  SELECT task_id, task_kind_type_id, $6, $7
  FROM _pgdorm_cti_0
  RETURNING task_id, task_kind_type_id, extra_towels, peanut_refill_kg
)
SELECT _pgdorm_cti_1.task_id, _pgdorm_cti_1.task_kind_type_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.summary, _pgdorm_cti_0.claimed_by, _pgdorm_cti_0.done, _pgdorm_cti_1.extra_towels, _pgdorm_cti_1.peanut_refill_kg
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (task_id);
```
<!-- /dorm:sql -->

> [!TIP]
> **🦀 Ferris' basement: why string discriminators are forbidden**
>
> In pgdorm, `pg.discriminator(...)` **must** point to a `TypeTable` primary key, and every `variant=` must be a member of its `IntEnum`. That gives you three wins at once: 4-byte integer storage instead of repeated strings, a real foreign key to a self-documenting lookup table, and compile-time safety against typos like `variant="crad"`.

## 4. Room fixtures: open, multi-level inheritance

Not every hierarchy is a set of mutually exclusive kinds. A mammoth-sized mud bath can also carry a trunk shower, so `RoomFixture` has **no discriminator**, and roles are added per fixture with `pg.insert_subtype(...)`:

<!-- dorm:schema RoomFixture, Bath, MudBath, TrunkShower -->
```python title="examples/schema/ · RoomFixture, Bath, MudBath, TrunkShower"
class RoomFixture(HousekeepingTable):
    """Open class-table inheritance: one fixture may play several roles (bath and shower)."""

    room_fixture_id: Col[int] = pg.pk(default=pg.identity())
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    installed_on: Col[date]


class Bath(RoomFixture, joined=True):
    capacity_liters: Col[pg.Int4]


class MudBath(Bath, joined=True):
    mud_temp_c: Col[pg.Int2]


class TrunkShower(RoomFixture, joined=True):
    nozzle_count: Col[pg.Int2]
```
<!-- /dorm:schema -->

<!-- dorm:code inheritance_payments_tasks#fixtures_open_cti -->
```python title="examples/212_inheritance_payments_tasks.py · fixtures_open_cti" hl_lines="18 34 38 44"
async def fixtures_open_cti(pool: pg.Pool, rooms: list[Room]) -> None:
    # Open CTI without a discriminator, three levels deep: room_fixture -> bath -> mud_bath.
    # One writable-CTE INSERT fills all three tables in 1 RTT.
    async with pool.trace() as tr:
        spa = await pool.one(
            pg.insert(MudBath)
            .values(
                MudBath(
                    room_id=rooms[0].room_id,
                    installed_on=date(2026, 4, 1),
                    capacity_liters=900,
                    mud_temp_c=41,
                )
            )
            .returning(MudBath)
        )
    print(f"mud bath #{spa.room_fixture_id} across 3 tables in {tr.rtts} RTT")
    # => mud bath #1 across 3 tables in 1 RTT

    # Roles overlap: the same fixture is also a trunk shower (no discriminator to forbid it).
    await pool.execute(
        pg.insert_subtype(TrunkShower, room_fixture_id=spa.room_fixture_id, nozzle_count=6)
    )

    # An aliased subtype joins each ancestor as `<alias>__<ancestor>`; filters may use any level.
    hot = MudBath.alias("hot")
    warm_spas = await pool.all(
        pg.select(Room)
        .join(hot)
        .columns(Room.number, hot.capacity_liters, hot.mud_temp_c)
        .where(hot.mud_temp_c >= 40)
    )
    print("warm spas:", warm_spas)
    # => warm spas: [('101', 900, 41)]

    showers = await pool.all(pg.select(TrunkShower).columns(TrunkShower.room_id))
    print("trunk showers in rooms:", [room_id for (room_id,) in showers])
    # => trunk showers in rooms: [1]

    # Deleting a subtype deletes its root row, so every role of that fixture goes with it.
    gone = await pool.execute(pg.delete(MudBath).where(MudBath.installed_on < date(2026, 5, 1)))
    left = await pool.all(pg.select(RoomFixture))
    print(f"retired {gone} fixture(s); fixtures left: {len(left)}")
    # => retired 1 fixture(s); fixtures left: 0
```
<!-- /dorm:code -->

**What just happened**

- One writable-CTE `INSERT` filled `room_fixture`, `bath` and `mud_bath` in a single round trip.
- `pg.insert_subtype(TrunkShower, room_fixture_id=...)` gave the same fixture a second role. Open CTI allows overlapping roles; a discriminated hierarchy like `Task` would refuse.
- `MudBath.alias("hot")` joins `bath AS hot__bath` and `room_fixture AS hot__room_fixture`, so the filter on `mud_temp_c` and the projection of `capacity_liters` each read the right table. Joining it from `Room` follows `room_fixture.room_id`.
- `pg.delete(MudBath)` deleted the `room_fixture` row; `ON DELETE CASCADE` removed every role it had, the shower included.

## What PostgreSQL actually received

<!-- dorm:wire inheritance_payments_tasks -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 22 statements in 21 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 67 statements omitted · full transcript in examples/__wire__/inheritance_payments_tasks.sql

-- ── round trip 1 · 2 statements pipelined ──
BEGIN;
INSERT INTO dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 2 ──
INSERT INTO room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8), ($9, $10, $11, $12, $13, $14, $15, $16), ($17, $18, $19, $20, $21, $22, $23, $24), ($25, $26, $27, $28, $29, $30, $31, $32), ($33, $34, $35, $36, $37, $38, $39, $40), ($41, $42, $43, $44, $45, $46, $47, $48), ($49, $50, $51, $52, $53, $54, $55, $56), ($57, $58, $59, $60, $61, $62, $63, $64), ($65, $66, $67, $68, $69, $70, $71, $72), ($73, $74, $75, $76, $77, $78, $79, $80), ($81, $82, $83, $84, $85, $86, $87, $88), ($89, $90, $91, $92, $93, $94, $95, $96)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service;
-- → 12 rows

-- ── round trip 3 ──
INSERT INTO guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
-- → 3 rows

-- ── round trip 4 ──
COMMIT;

-- ── round trip 5 ──
INSERT INTO booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at;
-- → 1 row

-- ── round trip 6 ──
INSERT INTO payment (payment_method_type_id, booking_id, amount, card_last4)
VALUES ($1, $2, $3, $4);
-- → 1 affected

-- ── round trip 7 ──
INSERT INTO payment (payment_method_type_id, booking_id, amount, iban)
VALUES ($1, $2, $3, $4);
-- → 1 affected

-- ── round trip 8 ──
INSERT INTO payment (payment_method_type_id, booking_id, amount, voucher_code)
VALUES ($1, $2, $3, $4);
-- → 1 affected

-- ── round trip 9 ──
SELECT payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4, iban, voucher_code
FROM payment
ORDER BY payment_id ASC;
-- → 3 rows

-- ── round trip 10 ──
SELECT payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4
FROM payment
WHERE payment_method_type_id = $1;
-- → 1 row

-- ── round trip 11 ──
SELECT payment_method_type.code, payment.amount
FROM payment
JOIN payment_method_type USING (payment_method_type_id)
ORDER BY payment.payment_id ASC;
-- → 3 rows

-- ── round trip 12 ──
WITH _pgdorm_cti_0 AS (
  INSERT INTO task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO cleaning_task (task_id, task_kind_type_id, extra_towels, peanut_refill_kg)
  SELECT task_id, task_kind_type_id, $6, $7
  FROM _pgdorm_cti_0
  RETURNING task_id, task_kind_type_id, extra_towels, peanut_refill_kg
)
SELECT _pgdorm_cti_1.task_id, _pgdorm_cti_1.task_kind_type_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.summary, _pgdorm_cti_0.claimed_by, _pgdorm_cti_0.done, _pgdorm_cti_1.extra_towels, _pgdorm_cti_1.peanut_refill_kg
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (task_id);
-- → 1 row

-- ── round trip 13 ──
WITH _pgdorm_cti_0 AS (
  INSERT INTO task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO maintenance_task (task_id, task_kind_type_id, requires_welder, parts_cost)
  SELECT task_id, task_kind_type_id, $6, $7
  FROM _pgdorm_cti_0
  RETURNING task_id, task_kind_type_id, requires_welder, parts_cost
)
SELECT _pgdorm_cti_1.task_id, _pgdorm_cti_1.task_kind_type_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.summary, _pgdorm_cti_0.claimed_by, _pgdorm_cti_0.done, _pgdorm_cti_1.requires_welder, _pgdorm_cti_1.parts_cost
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (task_id);
-- → 1 row

-- ── round trip 14 ──
SELECT maintenance_task.task_id, maintenance_task.task_kind_type_id, task.room_id, task.summary, task.claimed_by, task.done, maintenance_task.requires_welder, maintenance_task.parts_cost
FROM maintenance_task
JOIN task USING (task_id)
WHERE maintenance_task.requires_welder IS TRUE;
-- → 1 row

-- ── round trip 15 ──
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done
FROM task
ORDER BY task_id ASC;
-- → 2 rows

-- ── round trip 16 ──
WITH _pgdorm_cti_0 AS (
  INSERT INTO room_fixture (room_id, installed_on)
  VALUES ($1, $2)
  RETURNING room_fixture_id, room_id, installed_on
), _pgdorm_cti_1 AS (
  INSERT INTO bath (room_fixture_id, capacity_liters)
  SELECT room_fixture_id, $3
  FROM _pgdorm_cti_0
  RETURNING room_fixture_id, capacity_liters
), _pgdorm_cti_2 AS (
  INSERT INTO mud_bath (room_fixture_id, mud_temp_c)
  SELECT room_fixture_id, $4
  FROM _pgdorm_cti_1
  RETURNING room_fixture_id, mud_temp_c
)
SELECT _pgdorm_cti_2.room_fixture_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.installed_on, _pgdorm_cti_1.capacity_liters, _pgdorm_cti_2.mud_temp_c
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (room_fixture_id)
JOIN _pgdorm_cti_2 USING (room_fixture_id);
-- → 1 row

-- ── round trip 17 ──
INSERT INTO trunk_shower (room_fixture_id, nozzle_count)
VALUES ($1, $2);
-- → 1 affected

-- ── round trip 18 ──
SELECT room.number, hot__bath.capacity_liters, hot.mud_temp_c
FROM room
JOIN room_fixture AS hot__room_fixture ON room.room_id = hot__room_fixture.room_id
JOIN mud_bath AS hot ON hot__room_fixture.room_fixture_id = hot.room_fixture_id
JOIN bath AS hot__bath ON hot.room_fixture_id = hot__bath.room_fixture_id
WHERE hot.mud_temp_c >= $1;
-- → 1 row

-- ── round trip 19 ──
SELECT room_fixture.room_id
FROM trunk_shower
JOIN room_fixture USING (room_fixture_id);
-- → 1 row

-- ── round trip 20 ──
DELETE FROM room_fixture
USING mud_bath, bath
WHERE bath.room_fixture_id = mud_bath.room_fixture_id AND room_fixture.room_fixture_id = mud_bath.room_fixture_id AND room_fixture.installed_on < $1;
-- → 1 affected

-- ── round trip 21 ──
SELECT room_fixture_id, room_id, installed_on
FROM room_fixture;
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Modeled compact polymorphic rows with STI (`Payment` → `CardPayment`, `BankTransfer`, `VoucherPayment`)
> - [x] Hydrated exact Python subclasses from a base `pg.select(Payment)` query
> - [x] Modeled wide subtype tables with CTI (`joined=True`) on `Task`
> - [x] Inserted across base + subtype tables atomically in 1 RTT via a writable CTE
> - [x] Backed every discriminator with a `TypeTable` foreign key instead of magic strings

> [!TIP]
> **🧪 Try it yourself**
>
> Open the wire transcript above and find the `CREATE TABLE "payment"` setup in `examples/__wire__/inheritance_payments_tasks.sql`. Look at the disjoint `CHECK` constraints pgdorm generated automatically for each payment variant.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/models/inheritance/test_inheritance.py`](../../tests/integration/models/inheritance/test_inheritance.py) · [`tests/integration/models/grid/test_grid.py`](../../tests/integration/models/grid/test_grid.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"3 AM housekeeping shift starts in ten minutes. Three keepers grabbed the SAME room last night and woke Jumbo up three times. Build a task queue — and NO, we are NOT buying a message broker."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 6 · No Double Bookings](06_temporal_bookings.md) | [Chapter 8 · The 3 AM Task Board →](08_transactions_locks_queue.md) |
<!-- /dorm:nav -->
