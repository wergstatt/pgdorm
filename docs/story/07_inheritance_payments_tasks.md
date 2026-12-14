# Chapter 7 — Payments & Chores

<!-- dorm:hero -->
**Act II · Chapter 7** · 🕛 Week 2 · Saturday 09:30 · ⏱ 12 min read · 🥜🥜🥜◌◌

`discriminator()` · `single-table inheritance` · `1:1 FK composition` · `polymorphic loads`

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

1. **Single-Table Inheritance (STI)** for `Payment` (`CardPayment`, `BankTransfer`, `VoucherPayment`) and `Task` (`CleaningTask`, `MaintenanceTask`) — one fast table guarded by a `TypeTable` integer discriminator and auto-generated disjoint `CHECK` constraints.
2. **Composable 1:1 unique-FK roles** for room fixtures (`RoomFixture` ← `Bath` ← `MudBath`, plus `TrunkShower` on the same `RoomFixture`) — when one entity can play overlapping optional roles at the same time.

Both polymorphic tables use a **TypeTable integer discriminator** (`pg.discriminator(...)`) — never free-text strings.

> [!WARNING]
> **🐼 The Panda's plan**
>
> A `payment_type VARCHAR` discriminator plus twelve nullable columns with no constraints. Six months later, a bug writes `payment_type = 'credit_card'` with `voucher_code = 'FREE'` and `card_last4 = NULL`, and the nightly accounting job crashes at 02:00.

## 1. Single-table inheritance (`Payment` and `Task`)

![Single-table inheritance on payment and task](../assets/art/diagrams/inheritance.svg)

Look at how both hierarchies are declared in [`examples/schema/__init__.py`](../../examples/schema/__init__.py):

<!-- dorm:schema Payment, CardPayment, BankTransfer, VoucherPayment, Task, CleaningTask, MaintenanceTask -->
```python title="examples/schema/ · Payment, CardPayment, BankTransfer, VoucherPayment, Task, CleaningTask, MaintenanceTask"
class Payment(DeskTable):
    payment_id: Col[int] = pg.pk()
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
    task_id: Col[int] = pg.pk()
    task_kind_type_id: Col[TaskKindType] = pg.discriminator(TaskKindType)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    summary: Col[str]
    claimed_by: Col[str | None] = pg.col(default=None)
    done: Col[bool] = pg.col(default=False)


class CleaningTask(Task, variant=TaskKindType.CLEANING):
    extra_towels: Col[pg.Int2] = pg.col(default=2)
    peanut_refill_kg: Col[pg.Int2] = pg.col(default=5)


class MaintenanceTask(Task, variant=TaskKindType.MAINTENANCE):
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

## 3. Single-table tasks with polymorphic queries

`Task` follows the same clean STI pattern for housekeeping (`CleaningTask`) and repair (`MaintenanceTask`) jobs — both variants insert in 1 pipelined round trip and hydrate directly to their concrete subclasses:

<!-- dorm:code inheritance_payments_tasks#polymorphic_tasks_sti -->
```python title="examples/inheritance_payments_tasks.py · polymorphic_tasks_sti" hl_lines="31 33 35 44 48 49"
async def polymorphic_tasks_sti(pool: pg.Pool, rooms: list[Room]) -> None:
    # Single-table inheritance (`variant=...`) stores CleaningTask & MaintenanceTask in one `task`
    # table with a TypeTable discriminator, so both insert in 1 pipelined RTT and hydrate typed.
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_clean = pipe.add(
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
        h_maint = pipe.add(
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
    clean, maint = h_clean.one(), h_maint.one()
    print(f"inserted 2 STI tasks in {tr.rtts} RTT")
    # => inserted 2 STI tasks in 1 RTT
    print(f"cleaning #{clean.task_id}: {clean.peanut_refill_kg}kg peanuts")
    # => cleaning #1: 6kg peanuts
    print(f"maintenance #{maint.task_id}: welder={maint.requires_welder} cost={maint.parts_cost}")
    # => maintenance #2: welder=True cost=145.50

    # Querying `MaintenanceTask` auto-filters by discriminator; querying `Task` hydrates subclasses.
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

- `Task` uses single-table inheritance backed by `TaskKindType` (`INT4` PK + FK + auto-generated `CHECK` constraints enforcing disjoint variant columns).
- `pg.select(MaintenanceTask)` automatically filters `WHERE task_kind_type_id = $1` and returns typed `MaintenanceTask` objects.
- `pg.select(Task)` hydrates polymorphic `CleaningTask` / `MaintenanceTask` instances in a single query.

> [!TIP]
> **🦀 Ferris' basement: why string discriminators are forbidden**
>
> In pgdorm, `pg.discriminator(...)` **must** point to a `TypeTable` primary key, and every `variant=` must be a member of its `IntEnum`. That gives you three wins at once: 4-byte integer storage instead of repeated strings, a real foreign key to a self-documenting lookup table, and compile-time safety against typos like `variant="crad"`.

## 4. Room fixtures: composable 1:1 unique-FK roles

Not every hierarchy is a set of mutually exclusive kinds. A mammoth-sized mud bath can also carry a trunk shower, so `RoomFixture` acts as the anchor table and each role (`Bath`, `MudBath`, `TrunkShower`) attaches via a 1:1 `unique=True` foreign key:

<!-- dorm:schema RoomFixture, Bath, MudBath, TrunkShower -->
```python title="examples/schema/ · RoomFixture, Bath, MudBath, TrunkShower"
class RoomFixture(OpsTable):
    """Composable fixture anchor: one fixture may play several roles via 1:1 unique FKs."""

    room_fixture_id: Col[int] = pg.pk()
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    installed_on: Col[date]


class Bath(OpsTable):
    bath_id: Col[int] = pg.pk()
    room_fixture_id: Col[int] = pg.fk(RoomFixture, on_delete=pg.enums.OnDelete.CASCADE, unique=True)
    capacity_liters: Col[pg.Int4]


class MudBath(OpsTable):
    mud_bath_id: Col[int] = pg.pk()
    bath_id: Col[int] = pg.fk(Bath, on_delete=pg.enums.OnDelete.CASCADE, unique=True)
    mud_temp_c: Col[pg.Int2]


class TrunkShower(OpsTable):
    trunk_shower_id: Col[int] = pg.pk()
    room_fixture_id: Col[int] = pg.fk(RoomFixture, on_delete=pg.enums.OnDelete.CASCADE, unique=True)
    nozzle_count: Col[pg.Int2]
```
<!-- /dorm:schema -->

<!-- dorm:code inheritance_payments_tasks#fixtures_one_to_one_composition -->
```python title="examples/inheritance_payments_tasks.py · fixtures_one_to_one_composition" hl_lines="23 37 39 47"
async def fixtures_one_to_one_composition(pool: pg.Pool, rooms: list[Room]) -> None:
    # Overlapping optional roles use explicit 1:1 unique FKs: RoomFixture -> Bath -> MudBath
    # plus TrunkShower on the same RoomFixture (no discriminator needed, standard CASCADE deletes).
    async with pool.transaction() as tx:
        fixture = await tx.one(
            pg.insert(RoomFixture)
            .values(RoomFixture(room_id=rooms[0].room_id, installed_on=date(2026, 4, 1)))
            .returning(RoomFixture)
        )
        bath = await tx.one(
            pg.insert(Bath)
            .values(Bath(room_fixture_id=fixture.room_fixture_id, capacity_liters=900))
            .returning(Bath)
        )
        async with tx.pipeline(commit=True) as pipe:
            pipe.add(pg.insert(MudBath).values(MudBath(bath_id=bath.bath_id, mud_temp_c=41)))
            pipe.add(
                pg.insert(TrunkShower).values(
                    TrunkShower(room_fixture_id=fixture.room_fixture_id, nozzle_count=6)
                )
            )
    print(f"composed mud bath + trunk shower on fixture #{fixture.room_fixture_id}")
    # => composed mud bath + trunk shower on fixture #1

    # Explicit JOINs traverse the 1:1 composition graph cleanly with zero hidden magic.
    async with pool.pipeline() as pipe:
        h_warm_spas = pipe.add(
            pg.select(Room)
            .join(RoomFixture)
            .join(Bath)
            .join(MudBath)
            .columns(Room.number, Bath.capacity_liters, MudBath.mud_temp_c)
            .where(MudBath.mud_temp_c >= 40)
        )
        h_showers = pipe.add(pg.select(TrunkShower).join(RoomFixture).columns(RoomFixture.room_id))
    print("warm spas:", h_warm_spas.all())
    # => warm spas: [('101', 900, 41)]
    print("trunk showers in rooms:", [room_id for (room_id,) in h_showers.all()])
    # => trunk showers in rooms: [1]

    # Deleting the root RoomFixture cascades cleanly to Bath, MudBath, and TrunkShower.
    gone = await pool.execute(
        pg.delete(RoomFixture).where(RoomFixture.installed_on < date(2026, 5, 1))
    )
    left = await pool.all(pg.select(RoomFixture))
    print(f"retired {gone} fixture(s); fixtures left: {len(left)}")
    # => retired 1 fixture(s); fixtures left: 0
```
<!-- /dorm:code -->

**What just happened**

- `RoomFixture`, `Bath`, `MudBath`, and `TrunkShower` each keep their own `<table_name>_id` primary key and attach to their parent via an `ON DELETE CASCADE` `unique=True` foreign key.
- Inserting `MudBath` and `TrunkShower` on the same `RoomFixture` is ordinary relational composition — no special inheritance syntax required.
- Explicit `.join(RoomFixture).join(Bath).join(MudBath)` traverses the composition graph with zero hidden joins.
- `pg.delete(RoomFixture)` cascades cleanly down to `Bath`, `MudBath`, and `TrunkShower` via PostgreSQL `ON DELETE CASCADE`.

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
> - [x] Modeled polymorphic rows with STI (`Payment` and `Task`) backed by `TypeTable` discriminators
> - [x] Hydrated exact Python subclasses from root `pg.select(Payment)` and `pg.select(Task)` queries
> - [x] Modeled overlapping optional roles (`RoomFixture` / `Bath` / `MudBath` / `TrunkShower`) via 1:1 `unique=True` foreign keys with `ON DELETE CASCADE`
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
