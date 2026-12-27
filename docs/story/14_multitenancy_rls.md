# Chapter 14 — Lisbon Can't See Porto

<!-- dorm:hero -->
**Act III · Chapter 14** · 🕛 Month 6 · 09:00 · ⏱ 11 min read · 🥜🥜🥜🥜◌

`enable_rls()` · `create_policy()` · `TxOptions(local_settings=...)` · `PgBouncer-safe`

▶ Run it yourself: [`examples/multitenancy_rls.py`](../../examples/multitenancy_rls.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Month 6, 09:00. Porto's receptionist opens the desk-notes screen and reads "Extra peanuts for Jumbo — Room 304 (Lisbon)."*
>
> **👩‍💻 Maya (worried):** Someone forgot `.where(FrontDeskNote.dormitory_id == current_dorm_id)` on one endpoint. One missing filter and two cities can see each other's notes!
>
> **🦒 Gerald (smug):** Just remember to write `WHERE dormitory_id = ...` on every single query forever! Or run `SET app.dormitory_id = '1'` on the connection!
>
> **🦏 Rocco (worried):** Do NOT use session-level `SET` behind me! When Lisbon's transaction finishes, I hand that connection straight to Porto — they'll inherit Lisbon's tenant!

## The mission

Application-level `WHERE tenant_id = ...` filters fail open: forget it once and you have a data leak. Session-level `SET` breaks catastrophically behind PgBouncer in transaction pooling mode. Maya enforces **database-level Row-Level Security (RLS)** that is 100% PgBouncer-safe and still costs **1 RTT**:

1. enable forced RLS on `FrontDeskNote` with typed `pgdorm.migrate` DDL operations,
2. attach a `USING` + `WITH CHECK` policy bound to `current_setting('app.dormitory_id', true)::bigint`,
3. pass `pgd.TxOptions(local_settings={DORM_ID_SETTING: lis_id}), role=pgd.Role(RLS_ROLE)` into `pool.transaction(...)` so `set_config(..., true)` is transaction-scoped and fused into the same 1-RTT pipeline.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Either rely on human discipline to never miss a `WHERE dormitory_id = ?` across 200 endpoints, or execute session-scoped `SET app.dormitory_id = '1'` before queries. Behind Rocco's transaction pooler, a forgotten `RESET` leaks Tenant A's credentials straight into Tenant B's next request.

## 1. Enable forced RLS with typed DDL

> [!NOTE]
> **Chapter demo role:** PostgreSQL superusers bypass RLS unless you switch to a `NOBYPASSRLS` role. To run this chapter locally on a stock PostgreSQL container, create the demo role once:
>
> ```sql
> CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;
> ```

![Transaction-scoped set_config setting app.dormitory_id so PostgreSQL RLS hides Porto rows from Lisbon and resets on COMMIT](../assets/art/diagrams/rls.svg)

Notice we use `pgdorm.migrate` (`pgm`) for typed DDL operations, including grants and RLS policies:

<!-- dorm:schema FrontDeskNote -->
```python title="examples/schema/ · FrontDeskNote"
class FrontDeskNote(OpsTable, optimistic_lock=True):
    front_desk_note_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    room_id: Col[int | None] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.SET_NULL, default=None)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.dormitory_id, cls.room_id),)
```
<!-- /dorm:schema -->

<!-- dorm:code multitenancy_rls#configure_rls -->
```python title="examples/multitenancy_rls.py · configure_rls"
async def configure_rls(pool: pgd.Pool) -> tuple[int, int]:
    await pool.create_all(*ACT1_TABLES, FrontDeskNote, RatePlan, StayQuote)
    lis, opo = await pool.all(
        pgd.insert_many(
            Dormitory,
            [
                Dormitory(
                    code="LIS",
                    name="The Elephant Dormitory — Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 5, 1),
                ),
                Dormitory(
                    code="OPO",
                    name="The Elephant Dormitory — Porto",
                    city="Porto",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 6, 1),
                ),
            ],
        ).returning(Dormitory)
    )
    # Typed DDL ops: FORCE RLS and bind a typed Setting[int] policy to `app.dormitory_id`.
    note_schema = FrontDeskNote.__pg_schema__ or "public"
    tenant_pred = FrontDeskNote.dormitory_id == DORM_ID_SETTING.current()
    await pgdm.apply_ddl(
        pool,
        pgdm.EnableRls(table=FrontDeskNote, force=True),
        pgdm.CreatePolicy(
            table=FrontDeskNote,
            name="dorm_isolation",
            cmd=pgdm.enums.PolicyCmd.ALL,
            using=tenant_pred,
            with_check=tenant_pred,
        ),
        schema=note_schema,
    )
    return lis.dormitory_id, opo.dormitory_id
```
<!-- /dorm:code -->

**What just happened**

- `pgdm.EnableRls(table=FrontDeskNote, force=True)` turns on Row-Level Security **and** `FORCE ROW LEVEL SECURITY` so even the table owner obeys the policy when assuming `pgdorm_rls_user` (`NOBYPASSRLS`).
- `pgdm.CreatePolicy(...)` defines both `USING` (filters reads/updates/deletes) and `WITH CHECK` (rejects cross-tenant inserts/updates) against PostgreSQL's `current_setting('app.dormitory_id', true)::bigint`.
- Putting the tenant key (`dormitory_id`) first in the composite index `pgd.Index(cls.dormitory_id, cls.room_id)` lets PostgreSQL serve RLS-filtered queries straight from the index.

## 2. Fuse `local_settings` into 1-RTT transactions

Now Lisbon and Porto run the **exact same unfiltered `pgd.select(FrontDeskNote)`** — and PostgreSQL guarantees each city only ever sees and writes its own rows:

<!-- dorm:code multitenancy_rls#exercise_tenant_isolation -->
```python title="examples/multitenancy_rls.py · exercise_tenant_isolation" hl_lines="17 36 45 59"
async def exercise_tenant_isolation(pool: pgd.Pool, lis_id: int, opo_id: int) -> None:
    # `local_settings` fuses `BEGIN` + `set_config(..., true)` + DML + `COMMIT` in 1 RTT
    # and stays 100% safe under PgBouncer transaction pooling (settings reset at COMMIT).
    async with (
        pool.trace() as tr,
        pool.transaction(
            pgd.TxOptions(local_settings={DORM_ID_SETTING: lis_id}), role=pgd.Role(RLS_ROLE)
        ) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.add(
            pgd.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=lis_id, message="Extra peanuts for Jumbo")
            )
        )
    print(f"Lisbon write fused with set_config in {tr.rtts} RTT")
    # => Lisbon write fused with set_config in 1 RTT

    async with pool.transaction(
        pgd.TxOptions(local_settings={DORM_ID_SETTING: opo_id}), role=pgd.Role(RLS_ROLE)
    ) as tx:
        await tx.execute(
            pgd.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=opo_id, message="Warm mud bath for Bram")
            )
        )

    # Lisbon front desk sees ONLY Lisbon rows; Porto sees ONLY Porto rows.
    async with pool.transaction(
        pgd.TxOptions(local_settings={DORM_ID_SETTING: lis_id}),
        read_only=True,
        role=pgd.Role(RLS_ROLE),
    ) as tx_lis:
        lis_notes = await tx_lis.all(pgd.select(FrontDeskNote))
    print("Lisbon sees:", [(n.dormitory_id, n.message) for n in lis_notes])
    # => Lisbon sees: [(1, 'Extra peanuts for Jumbo')]

    async with pool.transaction(
        pgd.TxOptions(local_settings={DORM_ID_SETTING: opo_id}),
        read_only=True,
        role=pgd.Role(RLS_ROLE),
    ) as tx_opo:
        opo_notes = await tx_opo.all(pgd.select(FrontDeskNote))
    print("Porto sees:", [(n.dormitory_id, n.message) for n in opo_notes])
    # => Porto sees: [(2, 'Warm mud bath for Bram')]

    # Cross-tenant write attempt is blocked by PostgreSQL RLS WITH CHECK (SQLSTATE 42501).
    try:
        async with pool.transaction(
            pgd.TxOptions(local_settings={DORM_ID_SETTING: lis_id}), role=pgd.Role(RLS_ROLE)
        ) as tx_bad:
            await tx_bad.execute(
                pgd.insert(FrontDeskNote).values(
                    FrontDeskNote(dormitory_id=opo_id, message="Sneaky cross-tenant note")
                )
            )
    except pgd.PostgresError as err:
        print(f"cross-tenant insert blocked by RLS: sqlstate={err.sqlstate}")
        # => cross-tenant insert blocked by RLS: sqlstate=42501
```
<!-- /dorm:code -->

**What just happened**

- `pool.transaction(pgd.TxOptions(local_settings={DORM_ID_SETTING: lis_id}), role=pgd.Role(RLS_ROLE))` compiles `set_config('role', $1, true)` and `set_config('app.dormitory_id', $2, true)`. The `true` flag means **transaction-local** (`SET LOCAL`): the moment `COMMIT` or `ROLLBACK` runs, PostgreSQL resets every setting automatically — 100% safe for Rocco's transaction pooler!
- Fused with `tx.pipeline(commit=True)`, `BEGIN` + `set_config` + `INSERT` + `COMMIT` all cross the wire in **1 RTT** (`tr.rtts == 1`).
- Reading `pgd.select(FrontDeskNote)` with **no `.where(...)` clause at all** returns only Lisbon's note for Lisbon and only Porto's note for Porto.
- When Lisbon attempts to insert a row tagged `dormitory_id=opo_id`, PostgreSQL's `WITH CHECK` policy rejects it with SQLSTATE `42501` (`insufficient_privilege`).

> [!TIP]
> **🦛 Otis's basement: PgBouncer transaction-pooling hygiene**
>
> When connecting through PgBouncer (`Pool.connect(..., pool_mode=pgd.enums.PoolMode.TRANSACTION)`), pgdorm automatically omits startup `options` (which would otherwise trigger `08P01` protocol errors), supports `prepared_statements=False` when proxies disable prepared statements, and ensures `local_settings=` always uses `set_config(..., true)` inside the transaction so no session state ever leaks between pooled tenants.

## 3. Tenant-safe references: composite keys with `SET NULL (column)`

Row-level security hides rows, but a foreign key could still point across tenants. A `StayQuote` therefore cites a `RatePlan` through the composite key `(dormitory_id, rate_plan_id)`, which can only match a plan of the quote's own dormitory:

<!-- dorm:schema RatePlan, StayQuote -->
```python title="examples/schema/ · RatePlan, StayQuote"
class RatePlan(DeskTable):
    """A dormitory's own named price plan; `(dormitory_id, rate_plan_id)` keys tenant-safe refs."""

    rate_plan_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    name: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Unique(cls.dormitory_id, cls.rate_plan_id),)


class StayQuote(DeskTable):
    """A price quoted to a guest; it can only cite its own dormitory's plans.

    Retiring a plan clears just `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`), so the quote
    keeps its NOT NULL `dormitory_id` and never leaks across tenants.
    """

    stay_quote_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pgd.fk(Guest, on_delete=pgd.enums.OnDelete.CASCADE)
    rate_plan_id: Col[int | None] = pgd.col(default=None)
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.ForeignKey(
                local_refs=(cls.dormitory_id, cls.rate_plan_id),
                ref_cols=(RatePlan.dormitory_id, RatePlan.rate_plan_id),
                on_delete=pgd.SetNull(cls.rate_plan_id),
            ),
        )
```
<!-- /dorm:schema -->

<!-- dorm:code multitenancy_rls#tenant_safe_rate_plans -->
```python title="examples/multitenancy_rls.py · tenant_safe_rate_plans" hl_lines="35 44"
async def tenant_safe_rate_plans(pool: pgd.Pool, lis_id: int, opo_id: int) -> None:
    # A quote cites a plan through the composite FK (dormitory_id, rate_plan_id) -> rate_plan,
    # so Lisbon can only ever quote Lisbon's own plans.
    async with pool.pipeline() as pipe:
        h_plans = pipe.add(
            pgd.insert_many(
                RatePlan,
                [
                    RatePlan(dormitory_id=lis_id, name="Lisbon Summer"),
                    RatePlan(dormitory_id=opo_id, name="Porto Winter"),
                ],
            ).returning(RatePlan)
        )
        h_jumbo = pipe.add(
            pgd.insert(Guest)
            .values(Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Savanna"))
            .returning(Guest)
        )
    lis_plan, opo_plan = h_plans.all()
    jumbo = h_jumbo.one()

    def quote(plan: RatePlan) -> StayQuote:
        return StayQuote(
            dormitory_id=lis_id,
            guest_id=jumbo.guest_id,
            rate_plan_id=plan.rate_plan_id,
            nightly_price=Decimal("240.00"),
        )

    summer = await pool.one(pgd.insert(StayQuote).values(quote(lis_plan)).returning(StayQuote))
    try:
        await pool.execute(pgd.insert(StayQuote).values(quote(opo_plan)))
    except pgd.ForeignKeyViolationError:
        print("Lisbon cannot quote Porto's plan")
        # => Lisbon cannot quote Porto's plan

    # Retiring a plan clears only `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`); the quote
    # keeps its NOT NULL `dormitory_id` instead of being deleted or orphaned across tenants.
    await pool.execute(pgd.delete(RatePlan).where(RatePlan.rate_plan_id == lis_plan.rate_plan_id))
    kept = await pool.one(
        pgd.select(StayQuote).where(StayQuote.stay_quote_id == summer.stay_quote_id)
    )
    print(f"quote kept for dormitory {kept.dormitory_id}, plan now {kept.rate_plan_id}")
    # => quote kept for dormitory 1, plan now None
```
<!-- /dorm:code -->

**What just happened**

- Quoting Porto's plan from a Lisbon quote failed with `ForeignKeyViolationError`, because no `rate_plan` row has Lisbon's `dormitory_id` together with Porto's `rate_plan_id`.
- `pgd.SetNull(cls.rate_plan_id)` compiled to PostgreSQL's `ON DELETE SET NULL (rate_plan_id)`. Retiring the plan cleared only the plan reference. A plain `SET NULL` would also have nulled the NOT NULL `dormitory_id` and failed.

## What PostgreSQL actually received

<!-- dorm:wire multitenancy_rls -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 26 statements in 14 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 4 statements pipelined ──
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3);
-- → 1 affected
COMMIT;

-- ── round trip 2 · 3 statements pipelined ──
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3);
-- → 1 affected

-- ── round trip 3 ──
COMMIT;

-- ── round trip 4 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note;
-- → 1 row

-- ── round trip 5 ──
COMMIT;

-- ── round trip 6 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
SELECT front_desk_note_id, dormitory_id, room_id, message, xmin
FROM ops.front_desk_note;
-- → 1 row

-- ── round trip 7 ──
COMMIT;

-- ── round trip 8 · 3 statements pipelined ──
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
INSERT INTO ops.front_desk_note (dormitory_id, room_id, message)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 42501

-- ── round trip 9 ──
ROLLBACK;

-- ── round trip 10 · 2 statements pipelined ──
INSERT INTO desk.rate_plan (dormitory_id, name)
SELECT u.c0, u.c1
FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord)
ORDER BY u.ord
RETURNING rate_plan_id, dormitory_id, name;
-- → 2 rows
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 11 ──
INSERT INTO desk.stay_quote (dormitory_id, guest_id, rate_plan_id, nightly_price)
VALUES ($1, $2, $3, $4)
RETURNING stay_quote_id, dormitory_id, guest_id, rate_plan_id, nightly_price;
-- → 1 row

-- ── round trip 12 ──
INSERT INTO desk.stay_quote (dormitory_id, guest_id, rate_plan_id, nightly_price)
VALUES ($1, $2, $3, $4);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23503

-- ── round trip 13 ──
DELETE FROM desk.rate_plan
WHERE rate_plan_id = $1;
-- → 1 affected

-- ── round trip 14 ──
SELECT stay_quote_id, dormitory_id, guest_id, rate_plan_id, nightly_price
FROM desk.stay_quote
WHERE stay_quote_id = $1;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Enabled forced Row-Level Security and policies with typed `pgdorm.migrate` DDL
> - [x] Scoped tenant context per transaction with `local_settings=` (`set_config(..., true)`)
> - [x] Fused `BEGIN` + tenant setup + write + `COMMIT` into 1 RTT
> - [x] Proved Lisbon and Porto are isolated on both reads and cross-tenant writes (`42501`)

> [!TIP]
> **🧪 Try it yourself**
>
> Look at `round trip 1` in the wire transcript above. Notice how `BEGIN`, the `set_config` calls, the `INSERT`, and `COMMIT` all travel in one flush. What would happen if a developer forgot `local_settings={DORM_ID_SETTING: ...}` completely? (Hint: `current_setting('app.dormitory_id', true)` returns `NULL`, and `dormitory_id = NULL` is never true — fail-closed!)

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/runtime/pipelining/test_pipelining.py`](../../tests/integration/runtime/pipelining/test_pipelining.py) · [`tests/integration/runtime/pgbouncer/test_pgbouncer.py`](../../tests/integration/runtime/pgbouncer/test_pgbouncer.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"The keycard door scanners just hit one million events a month. Queries for June are scanning last year's logs, and dropping old months locks the whole table. PARTITION IT!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 13 · The Nightly Feed](13_staging_and_merge_import.md) | [Chapter 15 · A Million Door Scans →](15_partitioning_door_events.md) |
<!-- /dorm:nav -->
