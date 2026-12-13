# Chapter 7 — Payments & Chores

<!-- dorm:hero -->
**Path 3 · Chapter 7** · 🕛 Week 2 · Saturday 09:30 · ⏱ 13 min read · 🥜🥜🥜◌◌

`discriminator()` · `single-table inheritance` · `class-table inheritance` · `polymorphic loads`

▶ Run it yourself: [`examples/inheritance_payments_tasks.py`](../../examples/inheritance_payments_tasks.py)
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
class Payment(DeskTable):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    payment_method_type_id: Col[PaymentMethodType] = pg.discriminator(PaymentMethodType)
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Money]
    paid_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class CardPayment(Payment, variant=PaymentMethodType.CARD):
    card_last4: Col[str]


class BankTransfer(Payment, variant=PaymentMethodType.TRANSFER):
    iban: Col[str] = pg.col(secret=True)


class VoucherPayment(Payment, variant=PaymentMethodType.VOUCHER):
    voucher_code: Col[str]


class Task(OpsTable):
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
```python title="examples/inheritance_payments_tasks.py · polymorphic_payments_sti" hl_lines="58 60 62"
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
    async with pool.pipeline() as pipe:
        pipe.add(
            pg.insert(CardPayment).values(
                CardPayment(
                    booking_id=booking.booking_id,
                    amount=Decimal("180.00"),
                    card_last4="4242",
                )
            )
        )
        pipe.add(
            pg.insert(BankTransfer).values(
                BankTransfer(
                    booking_id=booking.booking_id,
                    amount=Decimal("240.00"),
                    iban="PT50000201231234567890154",
                )
            )
        )
        pipe.add(
            pg.insert(VoucherPayment).values(
                VoucherPayment(
                    booking_id=booking.booking_id,
                    amount=Decimal("50.00"),
                    voucher_code="PEANUT-VIP",
                )
            )
        )

    # Querying the root `Payment` hydrates exact Python subclasses polymorphically;
    # querying a variant auto-injects `WHERE "payment_method_type_id" = $1`.
    async with pool.pipeline() as pipe:
        h_all = pipe.add(pg.select(Payment).order_by(Payment.payment_id.asc()))
        h_cards = pipe.add(pg.select(CardPayment))
        h_summary = pipe.add(
            pg.select(Payment)
            .join(PaymentMethodType)
            .columns(PaymentMethodType.code, Payment.amount)
            .order_by(Payment.payment_id.asc())
        )
    print("polymorphic types:", [type(p).__name__ for p in h_all.all()])
    # => polymorphic types: ['CardPayment', 'BankTransfer', 'VoucherPayment']
    print("card payments:", [(c.card_last4, str(c.amount)) for c in h_cards.all()])
    # => card payments: [('4242', '180.00')]
    print("payment ledger:", [(code, str(amt)) for code, amt in h_summary.all()])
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
```python title="examples/inheritance_payments_tasks.py · joined_tasks_cti" hl_lines="30 32 34 44 48 49"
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

    # Querying `MaintenanceTask` auto-joins `task` + `maintenance_task` and returns full models;
    # querying base `Task` lists the unified work queue without touching subtype tables.
    async with pool.pipeline() as pipe:
        h_welding = pipe.add(
            pg.select(MaintenanceTask).where(MaintenanceTask.requires_welder.is_true())
        )
        h_queue = pipe.add(pg.select(Task).order_by(Task.task_id.asc()))
    print("welding jobs:", [j.summary for j in h_welding.all()])
    # => welding jobs: ['Weld mammoth bunk ladder in 104']

    for task in h_queue.all():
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
  INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO ops.cleaning_task (task_id, task_kind_type_id, extra_towels, peanut_refill_kg)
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
class RoomFixture(OpsTable):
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
```python title="examples/inheritance_payments_tasks.py · fixtures_open_cti" hl_lines="18 36 38 44"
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
    async with pool.pipeline() as pipe:
        h_warm_spas = pipe.add(
            pg.select(Room)
            .join(hot)
            .columns(Room.number, hot.capacity_liters, hot.mud_temp_c)
            .where(hot.mud_temp_c >= 40)
        )
        h_showers = pipe.add(pg.select(TrunkShower).columns(TrunkShower.room_id))
    print("warm spas:", h_warm_spas.all())
    # => warm spas: [('101', 900, 41)]
    print("trunk showers in rooms:", [room_id for (room_id,) in h_showers.all()])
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
<summary>🔭 What PostgreSQL received: 17 statements in 11 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at;
-- → 1 row

-- ── round trip 2 · 3 statements pipelined ──
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, card_last4)
VALUES ($1, $2, $3, $4);
-- → 1 affected
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, iban)
VALUES ($1, $2, $3, $4);
-- → 1 affected
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, voucher_code)
VALUES ($1, $2, $3, $4);
-- → 1 affected

-- ── round trip 3 · 3 statements pipelined ──
SELECT payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4, iban, voucher_code
FROM desk.payment
ORDER BY payment_id ASC;
-- → 3 rows
SELECT payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4
FROM desk.payment
WHERE payment_method_type_id = $1;
-- → 1 row
SELECT payment_method_type.code, payment.amount
FROM desk.payment
JOIN core.payment_method_type USING (payment_method_type_id)
ORDER BY payment.payment_id ASC;
-- → 3 rows

-- ── round trip 4 ──
WITH _pgdorm_cti_0 AS (
  INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO ops.cleaning_task (task_id, task_kind_type_id, extra_towels, peanut_refill_kg)
  SELECT task_id, task_kind_type_id, $6, $7
  FROM _pgdorm_cti_0
  RETURNING task_id, task_kind_type_id, extra_towels, peanut_refill_kg
)
SELECT _pgdorm_cti_1.task_id, _pgdorm_cti_1.task_kind_type_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.summary, _pgdorm_cti_0.claimed_by, _pgdorm_cti_0.done, _pgdorm_cti_1.extra_towels, _pgdorm_cti_1.peanut_refill_kg
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (task_id);
-- → 1 row

-- ── round trip 5 ──
WITH _pgdorm_cti_0 AS (
  INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done)
  VALUES ($1, $2, $3, $4, $5)
  RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done
), _pgdorm_cti_1 AS (
  INSERT INTO ops.maintenance_task (task_id, task_kind_type_id, requires_welder, parts_cost)
  SELECT task_id, task_kind_type_id, $6, $7
  FROM _pgdorm_cti_0
  RETURNING task_id, task_kind_type_id, requires_welder, parts_cost
)
SELECT _pgdorm_cti_1.task_id, _pgdorm_cti_1.task_kind_type_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.summary, _pgdorm_cti_0.claimed_by, _pgdorm_cti_0.done, _pgdorm_cti_1.requires_welder, _pgdorm_cti_1.parts_cost
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (task_id);
-- → 1 row

-- ── round trip 6 · 2 statements pipelined ──
SELECT maintenance_task.task_id, maintenance_task.task_kind_type_id, task.room_id, task.summary, task.claimed_by, task.done, maintenance_task.requires_welder, maintenance_task.parts_cost
FROM ops.maintenance_task
JOIN ops.task USING (task_id)
WHERE maintenance_task.requires_welder IS TRUE;
-- → 1 row
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done
FROM ops.task
ORDER BY task_id ASC;
-- → 2 rows

-- ── round trip 7 ──
WITH _pgdorm_cti_0 AS (
  INSERT INTO ops.room_fixture (room_id, installed_on)
  VALUES ($1, $2)
  RETURNING room_fixture_id, room_id, installed_on
), _pgdorm_cti_1 AS (
  INSERT INTO ops.bath (room_fixture_id, capacity_liters)
  SELECT room_fixture_id, $3
  FROM _pgdorm_cti_0
  RETURNING room_fixture_id, capacity_liters
), _pgdorm_cti_2 AS (
  INSERT INTO ops.mud_bath (room_fixture_id, mud_temp_c)
  SELECT room_fixture_id, $4
  FROM _pgdorm_cti_1
  RETURNING room_fixture_id, mud_temp_c
)
SELECT _pgdorm_cti_2.room_fixture_id, _pgdorm_cti_0.room_id, _pgdorm_cti_0.installed_on, _pgdorm_cti_1.capacity_liters, _pgdorm_cti_2.mud_temp_c
FROM _pgdorm_cti_0
JOIN _pgdorm_cti_1 USING (room_fixture_id)
JOIN _pgdorm_cti_2 USING (room_fixture_id);
-- → 1 row

-- ── round trip 8 ──
INSERT INTO ops.trunk_shower (room_fixture_id, nozzle_count)
VALUES ($1, $2);
-- → 1 affected

-- ── round trip 9 · 2 statements pipelined ──
SELECT room.number, hot__bath.capacity_liters, hot.mud_temp_c
FROM ops.room
JOIN ops.room_fixture AS hot__room_fixture ON room.room_id = hot__room_fixture.room_id
JOIN ops.mud_bath AS hot ON hot__room_fixture.room_fixture_id = hot.room_fixture_id
JOIN ops.bath AS hot__bath ON hot.room_fixture_id = hot__bath.room_fixture_id
WHERE hot.mud_temp_c >= $1;
-- → 1 row
SELECT room_fixture.room_id
FROM ops.trunk_shower
JOIN ops.room_fixture USING (room_fixture_id);
-- → 1 row

-- ── round trip 10 ──
DELETE FROM ops.room_fixture
USING ops.mud_bath, ops.bath
WHERE bath.room_fixture_id = mud_bath.room_fixture_id AND room_fixture.room_fixture_id = mud_bath.room_fixture_id AND room_fixture.installed_on < $1;
-- → 1 affected

-- ── round trip 11 ──
SELECT room_fixture_id, room_id, installed_on
FROM ops.room_fixture;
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
