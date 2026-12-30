# Chapter 8 — The 3 AM Task Board

<!-- dorm:hero -->
**Act II · Chapter 8** · 🕛 Week 2 · Sunday 03:00 · ⏱ 11 min read · 🥜🥜🥜🥜◌

`savepoint()` · `advisory_xact_lock()` · `retry_transaction()` · `SKIP LOCKED` · `LISTEN/NOTIFY`

▶ Run it yourself: [`examples/transactions_locks_queue.py`](../../examples/transactions_locks_queue.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=closet -->
> *Week 2, Sunday 03:00. Three sleepy housekeepers stare at the same clipboard.*
>
> **👩‍💻 Maya (worried):** If Oskar and Sofia both ask for the next unclaimed task at the same second, they both grab Room 101!
>
> **🦒 Gerald (smug):** Just spin up a message broker cluster! And a separate cache for distributed locks! And a cron job to keep them in sync with PostgreSQL!
>
> **🦛 Otis (happy):** Or use the database you already have. PostgreSQL has savepoints, advisory locks, `SKIP LOCKED`, and `LISTEN/NOTIFY` built right in.

## The mission

Concurrency is where toy apps break. Before sunrise, Maya has to make two workflows rock-solid under parallel traffic:

1. **Safe loyalty adjustments:** serialize per-guest updates with a transaction-scoped advisory lock, recover cleanly from a failed nested step with a `SAVEPOINT`, and retry `SERIALIZABLE` conflicts automatically.
2. **A brokerless work queue:** enqueue tasks and wake idle housekeepers via `LISTEN/NOTIFY` (only if the transaction commits!), then let multiple workers claim distinct jobs concurrently with `FOR UPDATE SKIP LOCKED`.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Poll `SELECT * FROM task WHERE claimed_by IS NULL LIMIT 1` every 200 ms from every worker, then run `UPDATE task SET claimed_by = ...`. Without `FOR UPDATE SKIP LOCKED`, two workers select the exact same row and do the same chore twice — or block in a queue behind a slow worker holding a row lock.

## 1. Advisory locks, savepoints and serializable retries

Sometimes a business operation touches several statements, one optional sub-step might fail, and you still want the rest of the transaction to commit cleanly:

<!-- dorm:code transactions_locks_queue#savepoints_and_advisory_lock -->
```python title="examples/transactions_locks_queue.py · savepoints_and_advisory_lock" hl_lines="24 40"
async def savepoints_and_advisory_lock(pool: pgd.Pool, guest: Guest) -> None:
    # Serialize loyalty adjustments per guest with a transaction-scoped advisory lock,
    # and recover from a nested error using a PostgreSQL SAVEPOINT.
    async with pool.transaction() as tx:
        await tx.advisory_xact_lock(f"guest:{guest.guest_id}:loyalty")
        await tx.execute(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 200)
            .where(Guest.guest_id == guest.guest_id)
        )
        try:
            async with tx.savepoint():
                await tx.execute(
                    pgd.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 9_999)
                    .where(Guest.guest_id == guest.guest_id)
                )
                raise ValueError("bonus voucher expired")
        except ValueError:
            pass

    refreshed = await pool.one(pgd.select(Guest).where(Guest.guest_id == guest.guest_id))
    print(f"after savepoint rollback: {refreshed.first_name} has {refreshed.peanut_points} pts")
    # => after savepoint rollback: Jumbo has 200 pts

    # retry_transaction transparently retries serialization failures (40001) and deadlocks (40P01).
    async def award_bonus(tx: pgd.Transaction) -> int:
        updated = await tx.one(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 50)
            .where(Guest.guest_id == guest.guest_id)
            .returning(Guest.peanut_points)
        )
        return updated[0]

    total_pts = await pool.retry_transaction(
        award_bonus, options=pgd.TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE)
    )
    print(f"after serializable retry_transaction: {total_pts} pts")
    # => after serializable retry_transaction: 250 pts
```
<!-- /dorm:code -->

**What just happened**

- `tx.advisory_xact_lock("guest:1:loyalty")` hashes the string key into a PostgreSQL advisory lock that releases **automatically** when the transaction commits or rolls back — no leaked locks on crash.
- Inside `async with tx.savepoint():`, the bogus `+9,999` bonus raises `ValueError`. PostgreSQL rolls back **only** to the savepoint, leaving Jumbo's earlier `+200` points intact.
- `pool.retry_transaction(award_bonus, options=pgd.TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE))` runs the callback under `SERIALIZABLE` isolation and transparently retries PostgreSQL serialization failures (`40001`) and deadlocks (`40P01`) with backoff. Once PostgreSQL commits, `retry_transaction` never replays the callback: if a `tx.on_commit(...)` hook raises, all remaining hooks still run and their failures surface together in `pgd.errors.OnCommitError`; if the connection drops during `COMMIT`, `pgd.errors.OutcomeUnknownError` is raised instead of silently retrying.

## 2. A transactional work queue with `SKIP LOCKED` and `LISTEN/NOTIFY`

![Two concurrent workers claiming distinct rows with FOR UPDATE SKIP LOCKED while LISTEN/NOTIFY fires on COMMIT](../assets/art/diagrams/skip-locked.svg)

First, a tiny reusable claim helper that grabs the oldest unclaimed task without ever waiting on another worker's lock:

<!-- dorm:code transactions_locks_queue#claim_next_task -->
```python title="examples/transactions_locks_queue.py · claim_next_task"
async def claim_next_task(tx: pgd.Transaction, keeper: str) -> Task | None:
    # FOR UPDATE SKIP LOCKED lets multiple housekeepers grab distinct tasks with zero blocking.
    nxt = await tx.one_or_none(
        pgd.select(Task)
        .where(Task.claimed_by.is_null() & Task.done.is_false())
        .order_by(Task.task_id.asc())
        .limit(1)
        .for_update(skip_locked=True)
    )
    if nxt is None:
        return None
    return await tx.one(
        pgd.update(Task).set(claimed_by=keeper).where(Task.task_id == nxt.task_id).returning(Task)
    )
```
<!-- /dorm:code -->

Now pair it with `pool.listen(channel)` and transactional `tx.notify(...)`:

<!-- dorm:code transactions_locks_queue#housekeeping_queue_and_notify -->
```python title="examples/transactions_locks_queue.py · housekeeping_queue_and_notify" hl_lines="42 59 61 63"
async def housekeeping_queue_and_notify(pool: pgd.Pool, rooms: list[Room]) -> None:
    channel = pgd.Channel(f"dorm_tasks_{uuid.uuid4().hex[:8]}")

    async with pool.listen(channel) as listener:
        # Enqueue two cleaning tasks and notify listeners atomically on COMMIT.
        async with pool.transaction() as tx:
            t1 = await tx.one(
                pgd.insert(CleaningTask)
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
                pgd.insert(CleaningTask)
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
        assert note is not None and not isinstance(note, pgd.ListenGap)
        print(f"listener received committed alert: {note.payload}")
        # => listener received committed alert: queued:1,2

    # Typed pgd.Channel[T] encodes and decodes structured payloads end-to-end.
    alert_channel = pgd.Channel(f"dorm_typed_{uuid.uuid4().hex[:8]}", TaskAlert)
    async with pool.listen(alert_channel) as typed_listener:
        await pool.notify(alert_channel, TaskAlert(room="101", urgent=True))
        alert = await typed_listener.recv(timeout=2.0)
        assert alert is not None and not isinstance(alert, pgd.ListenGap)
        assert alert.payload == TaskAlert(room="101", urgent=True)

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
- **Reconnects & quiet channels:** If a `pool.listen(...)` connection drops and automatically reconnects, notifications published during the outage may have been lost. `Notification.reconnected=True` arrives on the **next** notification after reconnect — so on a quiet channel nothing arrives to surface it. Treat `NOTIFY` as a low-latency wakeup signal and reconcile against your durable queue table periodically (for example via `listener.recv(timeout=...)`).
- When `tx_a` (Maya) claims task #1, PostgreSQL locks that row until `tx_a` commits. While `tx_a` is still open, `tx_b` (Oskar) runs the exact same query with `.for_update(skip_locked=True)` — PostgreSQL skips the locked row and immediately hands Oskar task #2 with zero waiting.
- When Sofia asks next, no unlocked rows remain, so `claim_next_task` returns `None`.

> [!TIP]
> **🦛 Otis's basement: why `NOTIFY` + `SKIP LOCKED` beats a sidecar broker for small-to-medium queues**
>
> With a separate broker, writing a row to PostgreSQL and publishing a message are two different systems — if the process crashes between them, you lose a job or publish a ghost (the dual-write problem). Inside PostgreSQL, the `INSERT` and the `NOTIFY` commit atomically in the same WAL record, and `FOR UPDATE SKIP LOCKED` turns the table itself into a durable, crash-safe queue.

## 3. Optimistic concurrency with PostgreSQL `xmin` (`OptimisticLockError`)

When two clerks edit the same `FrontDeskNote` over an HTTP form (where you cannot hold a `FOR UPDATE` row lock across user think-time), declare `optimistic_lock=True` on the table and update with `pool.update(row, patch)` (or by primary key with `pool.update(note_id, patch, version=seen)`). `pgdorm` hydrates PostgreSQL's built-in `xmin` transaction-ID system column automatically and checks `WHERE pk = $1 AND xmin = $2` in **1 RTT** — zero manual `version` column needed:

<!-- dorm:code transactions_locks_queue#optimistic_locking_with_xmin -->
```python title="examples/transactions_locks_queue.py · optimistic_locking_with_xmin" hl_lines="38"
async def optimistic_locking_with_xmin(pool: pgd.Pool, dorm: Dormitory, room: Room) -> None:
    # optimistic_lock=True hydrates PostgreSQL's built-in `xmin` system column (zero version col).
    note = await pool.one(
        pgd.insert(FrontDeskNote)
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
    note_q = pgd.select(FrontDeskNote).where(
        FrontDeskNote.front_desk_note_id == note.front_desk_note_id
    )
    async with pool.pipeline() as pipe:
        h_oskar = pipe.add(note_q)
        h_maya = pipe.add(note_q)
    oskar_copy = h_oskar.one()
    maya_stale = h_maya.one()
    await pool.update(oskar_copy, pgd.Patch(FrontDeskNote, message="Extra peanuts + fresh hay"))

    # Maya's stale `xmin` is rejected cleanly with OptimisticLockError instead of clobbering Oskar.
    try:
        await pool.update(maya_stale, pgd.Patch(FrontDeskNote, message="Quiet floor"))
    except pgd.errors.OptimisticLockError:
        fresh = await pool.one(
            pgd.select(FrontDeskNote).where(
                FrontDeskNote.front_desk_note_id == note.front_desk_note_id
            )
        )
        merged = await pool.update(
            fresh, pgd.Patch(FrontDeskNote, message=f"{fresh.message}; quiet floor")
        )
        print(f"optimistic retry succeeded: {merged.message}")
        # => optimistic retry succeeded: Extra peanuts + fresh hay; quiet floor
```
<!-- /dorm:code -->

**What just happened**

- Oskar's `update` succeeded and advanced the row's PostgreSQL `xmin`.
- Maya's stale `update` matched zero rows and raised `pgd.errors.OptimisticLockError` instead of silently overwriting Oskar's edit — so Maya reloaded the fresh row, merged her change, and retried cleanly.

## 4. Transaction-scoped table locks (`tx.lock` / `pipe.lock`)

When a batch job needs a deterministic table-level lock without risking unbounded lock waits or AB-BA lock-order deadlocks, `tx.lock(...)` and `pipe.lock(...)` sort target tables deterministically, require an explicit `timeout=` or `nowait=True`, and fuse `set_config('lock_timeout', ..., true)` with `LOCK TABLE ...` into a single 1-RTT pipeline:

<!-- dorm:code transactions_locks_queue#table_locks_with_timeout -->
```python title="examples/transactions_locks_queue.py · table_locks_with_timeout" hl_lines="18"
async def table_locks_with_timeout(pool: pgd.Pool, guest: Guest) -> None:
    # Acquire a deterministic, timeout-guarded table lock fused with the query + COMMIT in 1 RTT.
    assert issubclass(pgd.errors.TransactionTimeoutError, pgd.errors.WireTimeoutError)
    async with (
        pool.transaction(pgd.TxOptions(timeout=timedelta(seconds=5))) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.lock(Guest, mode=pgd.enums.TableLockMode.SHARE_ROW_EXCLUSIVE, timeout=2.0)
        h_pts = pipe.add(
            pgd.select(Guest)
            .columns(Guest.peanut_points, pgd.xmax(Guest), pgd.ctid(Guest))
            .where(Guest.guest_id == guest.guest_id)
        )
    pts, row_xmax, row_ctid = h_pts.one()
    assert isinstance(row_xmax, int) and row_xmax >= 0
    assert isinstance(row_ctid, tuple)
    print(f"pipelined table lock verified peanut_points: {pts}")
    # => pipelined table lock verified peanut_points: 250
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire transactions_locks_queue -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 42 statements in 30 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 2 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended($1, $2));
-- → 1 row

-- ── round trip 2 ──
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2;
-- → 1 affected

-- ── round trip 3 ──
SAVEPOINT sp_1;

-- ── round trip 4 ──
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2;
-- → 1 affected

-- ── round trip 5 · 2 statements pipelined ──
ROLLBACK TO SAVEPOINT sp_1;
RELEASE SAVEPOINT sp_1;

-- ── round trip 6 ──
COMMIT;

-- ── round trip 7 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE guest_id = $1;
-- → 1 row

-- ── round trip 8 · 2 statements pipelined ──
BEGIN ISOLATION LEVEL SERIALIZABLE;
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2
RETURNING peanut_points;
-- → 1 row

-- ── round trip 9 ──
COMMIT;

-- ── round trip 10 · 2 statements pipelined ──
BEGIN;
INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg)
VALUES ($1, $2, $3, $4, $5, $6, $7)
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg;
-- → 1 row

-- ── round trip 11 ──
INSERT INTO ops.task (task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg)
VALUES ($1, $2, $3, $4, $5, $6, $7)
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg;
-- → 1 row

-- ── round trip 12 ──
SELECT pg_notify($1, $2);
-- → 1 row

-- ── round trip 13 ──
COMMIT;

-- ── round trip 14 · 2 statements pipelined ──
BEGIN;
SELECT pg_notify($1, $2);
-- → 1 row

-- ── round trip 15 ──
ROLLBACK;

-- ── round trip 16 ──
SELECT pg_notify($1, $2);
-- → 1 row

-- ── round trip 17 · 2 statements pipelined ──
BEGIN;
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED;
-- → 1 row

-- ── round trip 18 ──
UPDATE ops.task
SET claimed_by = $1
WHERE task_id = $2
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost;
-- → 1 row

-- ── round trip 19 · 2 statements pipelined ──
BEGIN;
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED;
-- → 1 row

-- ── round trip 20 ──
UPDATE ops.task
SET claimed_by = $1
WHERE task_id = $2
RETURNING task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost;
-- → 1 row

-- ── round trip 21 ──
SELECT task_id, task_kind_type_id, room_id, summary, claimed_by, done, extra_towels, peanut_refill_kg, requires_welder, parts_cost
FROM ops.task
WHERE claimed_by IS NULL AND done IS FALSE
ORDER BY task_id ASC
LIMIT $1
FOR UPDATE SKIP LOCKED;

-- ── round trip 22 ──
COMMIT;

-- ── round trip 23 ──
COMMIT;

-- ── round trip 24 ──
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3)
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin;
-- → 1 row

-- ── round trip 25 · 2 statements pipelined ──
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1;
-- → 1 row
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1;
-- → 1 row

-- ── round trip 26 ──
UPDATE ops.front_desk_note
SET message = $1
WHERE front_desk_note_id = $2 AND xmin = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin;
-- → 1 row

-- ── round trip 27 ──
UPDATE ops.front_desk_note
SET message = $1
WHERE front_desk_note_id = $2 AND xmin = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin;

-- ── round trip 28 ──
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1;
-- → 1 row

-- ── round trip 29 ──
UPDATE ops.front_desk_note
SET message = $1
WHERE front_desk_note_id = $2 AND xmin = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin;
-- → 1 row

-- ── round trip 30 · 5 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3);
-- → 1 row
LOCK TABLE desk.guest IN SHARE ROW EXCLUSIVE MODE;
SELECT peanut_points, xmax, ctid
FROM desk.guest
WHERE guest_id = $1;
-- → 1 row
COMMIT;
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
> **Also in `pgdorm`:** Collapse `SELECT ... FOR UPDATE SKIP LOCKED` + `UPDATE` into a single statement using `WriteCte` (`pgd.cte("claimed", dml_stmt)`) and `Update.from_` — see [Field Note 6 · Search, JSON & Advanced DML](field_notes_search_json_and_dml.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Month 2! We have THOUSANDS of guests now, the directory page takes four seconds on page 200, and I'm trying to check the dashboard from the harbour café on 15 ms Wi-Fi. SPEED IT UP."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 7 · Payments & Chores](07_inheritance_payments_tasks.md) | [Act III · High-Throughput Wire, Queries & Analytics →](act3/index.md) |
<!-- /dorm:nav -->
