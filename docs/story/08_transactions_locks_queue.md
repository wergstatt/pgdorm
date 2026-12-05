# Chapter 8 — The 3 AM Task Board

<!-- dorm:hero -->
**Path 3 · Chapter 8** · 🕛 Week 2 · Sunday 03:00 · ⏱ 10 min read · 🥜🥜🥜🥜◌

`savepoint()` · `advisory_xact_lock()` · `retry_transaction()` · `SKIP LOCKED` · `LISTEN/NOTIFY`

▶ Run it yourself: [`examples/196_transactions_locks_queue.py`](../../examples/196_transactions_locks_queue.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=closet -->
> *Week 2, Sunday 03:00. Three sleepy housekeepers stare at the same clipboard.*
>
> **👩‍💻 Maya (worried):** If Oskar and Sofia both ask for the next unclaimed task at the same second, they both grab Room 101!
>
> **🐼 Panda (smug):** Just spin up a message broker cluster! And a separate cache for distributed locks! And a cron job to keep them in sync with PostgreSQL!
>
> **🦀 Ferris (happy):** Or use the database you already have. PostgreSQL has savepoints, advisory locks, `SKIP LOCKED`, and `LISTEN/NOTIFY` built right in.

## The mission

Concurrency is where toy apps break. Before sunrise, Maya has to make two workflows rock-solid under parallel traffic:

1. **Safe loyalty adjustments:** serialize per-guest updates with a transaction-scoped advisory lock, recover cleanly from a failed nested step with a `SAVEPOINT`, and retry `SERIALIZABLE` conflicts automatically.
2. **A brokerless work queue:** enqueue tasks and wake idle housekeepers via `LISTEN/NOTIFY` (only if the transaction commits!), then let multiple workers claim distinct jobs concurrently with `FOR UPDATE SKIP LOCKED`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Poll `SELECT * FROM task WHERE claimed_by IS NULL LIMIT 1` every 200 ms from every worker, then run `UPDATE task SET claimed_by = ...`. Without `FOR UPDATE SKIP LOCKED`, two workers select the exact same row and do the same chore twice — or block in a queue behind a slow worker holding a row lock.

## 1. Advisory locks, savepoints and serializable retries

Sometimes a business operation touches several statements, one optional sub-step might fail, and you still want the rest of the transaction to commit cleanly:

<!-- dorm:code transactions_locks_queue#savepoints_and_advisory_lock -->
```python title="examples/196_transactions_locks_queue.py · savepoints_and_advisory_lock" hl_lines="24 40"
async def savepoints_and_advisory_lock(pool: pg.Pool, guest: Guest) -> None:
    # Serialize loyalty adjustments per guest with a transaction-scoped advisory lock,
    # and recover from a nested error using a PostgreSQL SAVEPOINT.
    async with pool.transaction() as tx:
        await tx.advisory_xact_lock(f"guest:{guest.guest_id}:loyalty")
        await tx.execute(
            pg.update(Guest)
            .set(peanut_points=Guest.peanut_points + 200)
            .where(Guest.guest_id == guest.guest_id)
        )
        try:
            async with tx.savepoint():
                await tx.execute(
                    pg.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 9_999)
                    .where(Guest.guest_id == guest.guest_id)
                )
                raise ValueError("bonus voucher expired")
        except ValueError:
            pass

    refreshed = await pool.one(pg.select(Guest).where(Guest.guest_id == guest.guest_id))
    print(f"after savepoint rollback: {refreshed.first_name} has {refreshed.peanut_points} pts")
    # => after savepoint rollback: Jumbo has 200 pts

    # retry_transaction transparently retries serialization failures (40001) and deadlocks (40P01).
    async def award_bonus(tx: pg.Transaction) -> int:
        updated = await tx.one(
            pg.update(Guest)
            .set(peanut_points=Guest.peanut_points + 50)
            .where(Guest.guest_id == guest.guest_id)
            .returning(Guest.peanut_points)
        )
        return updated[0]

    total_pts = await pool.retry_transaction(
        award_bonus, isolation=pg.enums.IsolationLevel.SERIALIZABLE
    )
    print(f"after serializable retry_transaction: {total_pts} pts")
    # => after serializable retry_transaction: 250 pts
```
<!-- /dorm:code -->

**What just happened**

- `tx.advisory_xact_lock("guest:1:loyalty")` hashes the string key into a PostgreSQL advisory lock that releases **automatically** when the transaction commits or rolls back — no leaked locks on crash.
- Inside `async with tx.savepoint():`, the bogus `+9,999` bonus raises `ValueError`. PostgreSQL rolls back **only** to the savepoint, leaving Jumbo's earlier `+200` points intact.
- `pool.retry_transaction(award_bonus, isolation=pg.enums.IsolationLevel.SERIALIZABLE)` runs the callback under `SERIALIZABLE` isolation and transparently retries PostgreSQL serialization failures (`40001`) and deadlocks (`40P01`) with backoff.

## 2. A transactional work queue with `SKIP LOCKED` and `LISTEN/NOTIFY`

![Two concurrent workers claiming distinct rows with FOR UPDATE SKIP LOCKED while LISTEN/NOTIFY fires on COMMIT](../assets/art/diagrams/skip-locked.svg)

First, a tiny reusable claim helper that grabs the oldest unclaimed task without ever waiting on another worker's lock:

<!-- dorm:code transactions_locks_queue#claim_next_task -->
```python title="examples/196_transactions_locks_queue.py · claim_next_task"
async def claim_next_task(tx: pg.Transaction, keeper: str) -> Task | None:
    # FOR UPDATE SKIP LOCKED lets multiple housekeepers grab distinct tasks with zero blocking.
    nxt = await tx.one_or_none(
        pg.select(Task)
        .where(Task.claimed_by.is_null() & Task.done.is_false())
        .order_by(Task.task_id.asc())
        .limit(1)
        .for_update(skip_locked=True)
    )
    if nxt is None:
        return None
    return await tx.one(
        pg.update(Task).set(claimed_by=keeper).where(Task.task_id == nxt.task_id).returning(Task)
    )
```
<!-- /dorm:code -->

Now pair it with `pool.listen(channel)` and transactional `tx.notify(...)`:

<!-- dorm:code transactions_locks_queue#housekeeping_queue_and_notify -->
```python title="examples/196_transactions_locks_queue.py · housekeeping_queue_and_notify" hl_lines="42 51 53 55"
async def housekeeping_queue_and_notify(pool: pg.Pool, rooms: list[Room]) -> None:
    channel = f"dorm_tasks_{uuid.uuid4().hex[:8]}"

    async with pool.listen(channel) as listener:
        # Enqueue two cleaning tasks and notify listeners atomically on COMMIT.
        async with pool.transaction() as tx:
            t1 = await tx.one(
                pg.insert(CleaningTask)
                .values(
                    CleaningTask(
                        room_id=rooms[0].room_id,
                        summary="Sweep peanut shells in 101",
                        peanut_refill_kg=3,
                    )
                )
                .returning(CleaningTask)
            )
            t2 = await tx.one(
                pg.insert(CleaningTask)
                .values(
                    CleaningTask(
                        room_id=rooms[3].room_id,
                        summary="Refill mud tub in 104",
                        extra_towels=6,
                    )
                )
                .returning(CleaningTask)
            )
            await tx.notify(channel, f"queued:{t1.task_id},{t2.task_id}")

        # Rolled-back transactions never deliver their NOTIFY payload.
        try:
            async with pool.transaction() as aborted:
                await aborted.notify(channel, "ghost:never-sent")
                raise RuntimeError("cancelled")
        except RuntimeError:
            pass

        note = await listener.recv(timeout=2.0)
        assert note is not None
        print(f"listener received committed alert: {note.payload}")
        # => listener received committed alert: queued:1,2

    # Two keepers hold open transactions simultaneously: keeper B skips keeper A's locked row.
    async with pool.transaction() as tx_a, pool.transaction() as tx_b:
        claimed_a = await claim_next_task(tx_a, "maya")
        claimed_b = await claim_next_task(tx_b, "oskar")
        claimed_c = await claim_next_task(tx_b, "sofia")
        assert claimed_a is not None and claimed_b is not None
        print(f"maya claimed: {claimed_a.summary}")
        # => maya claimed: Sweep peanut shells in 101
        print(f"oskar skipped locked row and claimed: {claimed_b.summary}")
        # => oskar skipped locked row and claimed: Refill mud tub in 104
        print(f"sofia saw remaining unclaimed task: {claimed_c}")
        # => sofia saw remaining unclaimed task: None
```
<!-- /dorm:code -->

**What just happened**

- `tx.notify(channel, payload)` is **transactional**: PostgreSQL only delivers the notification if `tx` commits. Notice the second transaction raises `RuntimeError("cancelled")`, so `"ghost:never-sent"` vanishes completely — your workers never wake up for phantom jobs!
- When `tx_a` (Maya) claims task #1, PostgreSQL locks that row until `tx_a` commits. While `tx_a` is still open, `tx_b` (Oskar) runs the exact same query with `.for_update(skip_locked=True)` — PostgreSQL skips the locked row and immediately hands Oskar task #2 with zero waiting.
- When Sofia asks next, no unlocked rows remain, so `claim_next_task` returns `None`.

> [!TIP]
> **🦀 Ferris' basement: why `NOTIFY` + `SKIP LOCKED` beats a sidecar broker for small-to-medium queues**
>
> With a separate broker, writing a row to PostgreSQL and publishing a message are two different systems — if the process crashes between them, you lose a job or publish a ghost (the dual-write problem). Inside PostgreSQL, the `INSERT` and the `NOTIFY` commit atomically in the same WAL record, and `FOR UPDATE SKIP LOCKED` turns the table itself into a durable, crash-safe queue.

## 3. Optimistic concurrency with PostgreSQL `xmin` (`OptimisticLockError`)

When two clerks edit the same `FrontDeskNote` over an HTTP form (where you cannot hold a `FOR UPDATE` row lock across user think-time), declare `optimistic_lock=True` on the table and update with `pool.update_versioned(row, patch)`. `pgdorm` hydrates PostgreSQL's built-in `xmin` transaction-ID system column automatically and checks `WHERE pk = $1 AND xmin = $2` in **1 RTT** — zero manual `version` column needed:

<!-- dorm:code transactions_locks_queue#optimistic_locking_with_xmin -->
```python title="examples/196_transactions_locks_queue.py · optimistic_locking_with_xmin" hl_lines="38"
async def optimistic_locking_with_xmin(pool: pg.Pool, dorm: Dormitory, room: Room) -> None:
    # optimistic_lock=True hydrates PostgreSQL's built-in `xmin` system column (zero version col).
    note = await pool.one(
        pg.insert(FrontDeskNote)
        .values(
            FrontDeskNote(
                dormitory_id=dorm.dormitory_id,
                room_id=room.room_id,
                message="Extra peanuts",
            )
        )
        .returning(FrontDeskNote)
    )
    # Two night clerks read the same row; Oskar commits first, advancing PostgreSQL's `xmin`.
    oskar_copy = await pool.one(
        pg.select(FrontDeskNote).where(FrontDeskNote.front_desk_note_id == note.front_desk_note_id)
    )
    maya_stale = await pool.one(
        pg.select(FrontDeskNote).where(FrontDeskNote.front_desk_note_id == note.front_desk_note_id)
    )
    await pool.update_versioned(
        oskar_copy, pg.Patch(FrontDeskNote, message="Extra peanuts + fresh hay")
    )

    # Maya's stale `xmin` is rejected cleanly with OptimisticLockError instead of clobbering Oskar.
    try:
        await pool.update_versioned(maya_stale, pg.Patch(FrontDeskNote, message="Quiet floor"))
    except pg.OptimisticLockError:
        fresh = await pool.one(
            pg.select(FrontDeskNote).where(
                FrontDeskNote.front_desk_note_id == note.front_desk_note_id
            )
        )
        merged = await pool.update_versioned(
            fresh, pg.Patch(FrontDeskNote, message=f"{fresh.message}; quiet floor")
        )
        print(f"optimistic retry succeeded: {merged.message}")
        # => optimistic retry succeeded: Extra peanuts + fresh hay; quiet floor
```
<!-- /dorm:code -->

**What just happened**

- Oskar's `update_versioned` succeeded and advanced the row's PostgreSQL `xmin`.
- Maya's stale `update_versioned` matched zero rows and raised `pg.OptimisticLockError` instead of silently overwriting Oskar's edit — so Maya reloaded the fresh row, merged her change, and retried cleanly.

## What PostgreSQL actually received

<!-- dorm:wire transactions_locks_queue -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 120 statements in 34 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 79 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS housekeeping;
CREATE SCHEMA IF NOT EXISTS front_desk;
CREATE OR REPLACE FUNCTION front_desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION front_desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country VARCHAR(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME NOT NULL,
  check_out TIME NOT NULL,
  city_tax NUMERIC(10, 2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk_urpuwojh PRIMARY KEY (dormitory_id),
  CONSTRAINT uq_ivjxbpoj UNIQUE (code),
  CONSTRAINT fk_hemmicsd FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS housekeeping.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_firfkjph PRIMARY KEY (room_id),
  CONSTRAINT uq_shlxfdur UNIQUE (dormitory_id, number),
  CONSTRAINT fk_jwckuaya FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500),
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON housekeeping.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON housekeeping.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS front_desk.guest (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id),
  CONSTRAINT uq_nrhxillz UNIQUE (public_id),
  CONSTRAINT uq_euqhjqyj UNIQUE (email),
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON front_desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_guelbjgz
  ON front_desk.guest USING gin ((front_desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON front_desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON front_desk.guest (loyalty_tier_type_id);
CREATE TABLE IF NOT EXISTS core.booking_status_type (
  booking_status_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_tvoondlt PRIMARY KEY (booking_status_type_id),
  CONSTRAINT uq_dqtlqyuy UNIQUE (code)
);
INSERT INTO core.booking_status_type (booking_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT (booking_status_type_id) DO NOTHING;
-- → 5 affected
CREATE TABLE IF NOT EXISTS core.booking_channel_type (
  booking_channel_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_syomxykx PRIMARY KEY (booking_channel_type_id),
  CONSTRAINT uq_ejhlwkrw UNIQUE (code)
);
INSERT INTO core.booking_channel_type (booking_channel_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (booking_channel_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS core.charge_kind_type (
  charge_kind_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_wumoiojt PRIMARY KEY (charge_kind_type_id),
  CONSTRAINT uq_goztnivt UNIQUE (code)
);
INSERT INTO core.charge_kind_type (charge_kind_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (charge_kind_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.payment_method_type (
  payment_method_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_glwwving PRIMARY KEY (payment_method_type_id),
  CONSTRAINT uq_wvevhspk UNIQUE (code)
);
INSERT INTO core.payment_method_type (payment_method_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (payment_method_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS core.task_kind_type (
  task_kind_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_umkvyitr PRIMARY KEY (task_kind_type_id),
  CONSTRAINT uq_saqyhgcl UNIQUE (code)
);
INSERT INTO core.task_kind_type (task_kind_type_id, code)
VALUES ($1, $2), ($3, $4)
ON CONFLICT (task_kind_type_id) DO NOTHING;
-- → 2 affected
CREATE TABLE IF NOT EXISTS front_desk.booking (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_pqoixbdn PRIMARY KEY (booking_id),
  CONSTRAINT uq_jdwdrdoy UNIQUE (reference_code),
  CONSTRAINT fk_kmdrxfhm FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_txdzmfwe FOREIGN KEY (primary_guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk_ehvcwbxj FOREIGN KEY (booking_status_type_id)
    REFERENCES core.booking_status_type (booking_status_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_yvntgxmo FOREIGN KEY (booking_channel_type_id)
    REFERENCES core.booking_channel_type (booking_channel_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ypybwupj
  ON front_desk.booking (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_anoydxhl
  ON front_desk.booking (primary_guest_id);
CREATE INDEX IF NOT EXISTS ix_mlojkudg
  ON front_desk.booking (booking_status_type_id);
CREATE INDEX IF NOT EXISTS ix_tzapozhe
  ON front_desk.booking (booking_channel_type_id);
CREATE TABLE IF NOT EXISTS front_desk.booking_guest (
  booking_guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  guest_id BIGINT NOT NULL,

  CONSTRAINT pk_hpkocowq PRIMARY KEY (booking_guest_id),
  CONSTRAINT uq_shpxujmv UNIQUE (booking_id, guest_id),
  CONSTRAINT fk_owzaamxo FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT fk_kmscejts FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_tkafqkqu
  ON front_desk.booking_guest (guest_id);
CREATE TABLE IF NOT EXISTS front_desk.charge (
  charge_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  charge_kind_type_id INTEGER NOT NULL,
  description TEXT NOT NULL,
  quantity SMALLINT NOT NULL DEFAULT 1,
  unit_price NUMERIC(10, 2) NOT NULL,
  amount NUMERIC(10, 2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL,

  CONSTRAINT pk_supbyifk PRIMARY KEY (charge_id),
  CONSTRAINT fk_jlslsoah FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT fk_jfqpchoa FOREIGN KEY (charge_kind_type_id)
    REFERENCES core.charge_kind_type (charge_kind_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ncwhvopn
  ON front_desk.charge (booking_id);
CREATE INDEX IF NOT EXISTS ix_mbrvrehx
  ON front_desk.charge (charge_kind_type_id);
CREATE TABLE IF NOT EXISTS front_desk.room_assignment (
  room_id BIGINT NOT NULL,
  stay DATERANGE NOT NULL,
  booking_id BIGINT NOT NULL,

  CONSTRAINT tp_wzmntgpa PRIMARY KEY (room_id, stay WITHOUT OVERLAPS),
  CONSTRAINT fk_dqbvthyd FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE,
  CONSTRAINT fk_ihznyawr FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_xenndxug
  ON front_desk.room_assignment (room_id);
CREATE INDEX IF NOT EXISTS ix_jlmokwcq
  ON front_desk.room_assignment (booking_id);
CREATE TABLE IF NOT EXISTS front_desk.rate (
  rate_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  valid_during DATERANGE NOT NULL,
  nightly_price NUMERIC(10, 2) NOT NULL,

  CONSTRAINT pk_kxdoprrl PRIMARY KEY (rate_id),
  CONSTRAINT tu_wvgwespn UNIQUE (dormitory_id, room_category_type_id, valid_during WITHOUT OVERLAPS),
  CONSTRAINT fk_btvqvwgh FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_etpolqpn FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_peqsrvxp
  ON front_desk.rate (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_miunbiwb
  ON front_desk.rate (room_category_type_id);
CREATE TABLE IF NOT EXISTS front_desk.payment (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10, 2) NOT NULL,
  paid_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT pk_xhzdjgew PRIMARY KEY (payment_id),
  CONSTRAINT fk_ecitomuj FOREIGN KEY (payment_method_type_id)
    REFERENCES core.payment_method_type (payment_method_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_glkhjuul FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT ck_yyagstqt CHECK ("payment_method_type_id" <> 1 OR ("card_last4" IS NOT NULL AND "iban" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK ("payment_method_type_id" <> 2 OR ("iban" IS NOT NULL AND "card_last4" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_lzbeeoik CHECK ("payment_method_type_id" <> 3 OR ("voucher_code" IS NOT NULL AND "card_last4" IS NULL AND "iban" IS NULL)),
  CONSTRAINT ck_atygaxke CHECK ("payment_method_type_id" IN (1, 2, 3))
);
CREATE INDEX IF NOT EXISTS ix_wiytzcyc
  ON front_desk.payment (payment_method_type_id);
CREATE INDEX IF NOT EXISTS ix_jxncxkqt
  ON front_desk.payment (booking_id);
CREATE TABLE IF NOT EXISTS housekeeping.task (
  task_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  task_kind_type_id INTEGER NOT NULL,
  room_id BIGINT NOT NULL,
  summary TEXT NOT NULL,
  claimed_by TEXT,
  done BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_gjebsfgw PRIMARY KEY (task_id),
  CONSTRAINT uq_zeycthav UNIQUE (task_id, task_kind_type_id),
  CONSTRAINT fk_mkqjrtgu FOREIGN KEY (task_kind_type_id)
    REFERENCES core.task_kind_type (task_kind_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_fhiwczny FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE,
  CONSTRAINT ck_uriyjvsi CHECK ("task_kind_type_id" IN (1, 2))
);
CREATE INDEX IF NOT EXISTS ix_htrdtxsl
  ON housekeeping.task (task_kind_type_id);
CREATE INDEX IF NOT EXISTS ix_aedcgeqy
  ON housekeeping.task (room_id);
CREATE TABLE IF NOT EXISTS housekeeping.cleaning_task (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 1,
  extra_towels SMALLINT NOT NULL DEFAULT 2,
  peanut_refill_kg SMALLINT NOT NULL DEFAULT 5,

  CONSTRAINT pk_hbyqsjbo PRIMARY KEY (task_id),
  CONSTRAINT fk_raxruhzq FOREIGN KEY (task_id, task_kind_type_id)
    REFERENCES housekeeping.task (task_id, task_kind_type_id) ON DELETE CASCADE,
  CONSTRAINT ck_diblexrr CHECK ("task_kind_type_id" = 1)
);
CREATE TABLE IF NOT EXISTS housekeeping.maintenance_task (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 2,
  requires_welder BOOLEAN NOT NULL DEFAULT false,
  parts_cost NUMERIC(10, 2) NOT NULL DEFAULT 0.00,

  CONSTRAINT pk_slfxspyd PRIMARY KEY (task_id),
  CONSTRAINT fk_hdzbrrqh FOREIGN KEY (task_id, task_kind_type_id)
    REFERENCES housekeeping.task (task_id, task_kind_type_id) ON DELETE CASCADE,
  CONSTRAINT ck_zfbkqsie CHECK ("task_kind_type_id" = 2)
);
CREATE TABLE IF NOT EXISTS housekeeping.front_desk_note (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL,

  CONSTRAINT pk_tqjhzfev PRIMARY KEY (front_desk_note_id),
  CONSTRAINT fk_nxfxutbe FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_vaarujcd FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_bjarnyne
  ON housekeeping.front_desk_note (dormitory_id, room_id);
CREATE INDEX IF NOT EXISTS ix_mapetmqh
  ON housekeeping.front_desk_note (room_id)
  WHERE room_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS front_desk.rate_plan (
  rate_plan_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  name TEXT NOT NULL,

  CONSTRAINT pk_abnjqshx PRIMARY KEY (rate_plan_id),
  CONSTRAINT uq_awnvhyfg UNIQUE (dormitory_id, rate_plan_id),
  CONSTRAINT fk_elvzrytw FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS front_desk.stay_quote (
  stay_quote_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  guest_id BIGINT NOT NULL,
  rate_plan_id BIGINT,
  nightly_price NUMERIC(10, 2) NOT NULL,

  CONSTRAINT pk_bmyvcygw PRIMARY KEY (stay_quote_id),
  CONSTRAINT fk_jqmecpex FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_xoroudcc FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE CASCADE,
  CONSTRAINT fk_hrktuvvc FOREIGN KEY (dormitory_id, rate_plan_id)
    REFERENCES front_desk.rate_plan (dormitory_id, rate_plan_id) ON DELETE SET NULL (rate_plan_id)
);
CREATE INDEX IF NOT EXISTS ix_ydtaiehl
  ON front_desk.stay_quote (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_tfcotxaw
  ON front_desk.stay_quote (guest_id);
CREATE INDEX IF NOT EXISTS ix_lokjjkid
  ON front_desk.stay_quote (dormitory_id, rate_plan_id);
CREATE TABLE IF NOT EXISTS housekeeping.room_fixture (
  room_fixture_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  room_id BIGINT NOT NULL,
  installed_on DATE NOT NULL,

  CONSTRAINT pk_hzkuvfiz PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_nklxioli FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_hdookahg
  ON housekeeping.room_fixture (room_id);
CREATE TABLE IF NOT EXISTS housekeeping.bath (
  room_fixture_id BIGINT NOT NULL,
  capacity_liters INTEGER NOT NULL,

  CONSTRAINT pk_bmipkvya PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_aqeeuzqz FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.room_fixture (room_fixture_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS housekeeping.mud_bath (
  room_fixture_id BIGINT NOT NULL,
  mud_temp_c SMALLINT NOT NULL,

  CONSTRAINT pk_cwvjowwn PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_mgvrgcea FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.bath (room_fixture_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS housekeeping.trunk_shower (
  room_fixture_id BIGINT NOT NULL,
  nozzle_count SMALLINT NOT NULL,

  CONSTRAINT pk_yxcwxdua PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_wsbjlsvk FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.room_fixture (room_fixture_id) ON DELETE CASCADE
);
CREATE OR REPLACE FUNCTION front_desk.immutable_reference_code_created_at_booking()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.reference_code IS DISTINCT FROM OLD.reference_code THEN
    RAISE EXCEPTION 'column ''reference_code'' is immutable' USING ERRCODE = 'restrict_violation';
  END IF;
  IF NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'column ''created_at'' is immutable' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_immutable_reference_code_created_at
  BEFORE UPDATE ON front_desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION front_desk.immutable_reference_code_created_at_booking();
CREATE OR REPLACE FUNCTION front_desk.stamp_updated_at_booking()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_stamp_updated_at
  BEFORE INSERT OR UPDATE ON front_desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION front_desk.stamp_updated_at_booking();
COMMIT;

-- … 41 more statements in examples/__wire__/transactions_locks_queue.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Serialized per-entity work with transaction-scoped `advisory_xact_lock()`
> - [x] Rolled back a failed sub-step cleanly with `tx.savepoint()`
> - [x] Handled `SERIALIZABLE` contention automatically with `retry_transaction()`
> - [x] Woke workers atomically on commit with `pool.listen()` and `tx.notify()`
> - [x] Claimed distinct jobs concurrently with `.for_update(skip_locked=True)`

> [!TIP]
> **🧪 Try it yourself**
>
> Remove `skip_locked=True` from `claim_next_task` (leaving `.for_update()`) and think through what happens when `tx_a` and `tx_b` run inside the same coroutine: why would `tx_b` deadlock waiting for `tx_a`?

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/runtime/listen/test_listen.py`](../../tests/integration/runtime/listen/test_listen.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** Collapse `SELECT ... FOR UPDATE SKIP LOCKED` + `UPDATE` into a single statement using `WriteCte` (`pg.cte("claimed", dml_stmt)`) and `Update.from_` — see [Field Note 6 · Search, JSON & Advanced DML](field_notes_search_json_and_dml.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Month 2! We have THOUSANDS of guests now, the directory page takes four seconds on page 200, and I'm trying to check the dashboard from the harbour café on 15 ms Wi-Fi. SPEED IT UP."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 7 · Payments & Chores](07_inheritance_payments_tasks.md) | [Path 4 · High-Throughput Wire, Queries & Analytics →](act3/index.md) |
<!-- /dorm:nav -->
