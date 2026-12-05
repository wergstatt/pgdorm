# Chapter 14 — Lisbon Can't See Porto

<!-- dorm:hero -->
**Path 4 · Chapter 14** · 🕛 Month 6 · 09:00 · ⏱ 11 min read · 🥜🥜🥜🥜◌

`enable_rls()` · `create_policy()` · `local_settings=` · `PgBouncer-safe`

▶ Run it yourself: [`examples/188_multitenancy_rls.py`](../../examples/188_multitenancy_rls.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Month 6, 09:00. Porto's receptionist opens the desk-notes screen and reads "Extra peanuts for Jumbo — Room 304 (Lisbon)."*
>
> **👩‍💻 Maya (worried):** Someone forgot `.where(FrontDeskNote.dormitory_id == current_dorm_id)` on one endpoint. One missing filter and two cities can see each other's notes!
>
> **🐼 Panda (smug):** Just remember to write `WHERE dormitory_id = ...` on every single query forever! Or run `SET app.dormitory_id = '1'` on the connection!
>
> **🦏 Rocco (worried):** Do NOT use session-level `SET` behind me! When Lisbon's transaction finishes, I hand that connection straight to Porto — they'll inherit Lisbon's tenant!

## The mission

Application-level `WHERE tenant_id = ...` filters fail open: forget it once and you have a data leak. Session-level `SET` breaks catastrophically behind PgBouncer in transaction pooling mode. Maya enforces **database-level Row-Level Security (RLS)** that is 100% PgBouncer-safe and still costs **1 RTT**:

1. enable forced RLS on `FrontDeskNote` with typed `pgdorm.migrate` DDL operations,
2. attach a `USING` + `WITH CHECK` policy bound to `current_setting('app.dormitory_id', true)::bigint`,
3. pass `local_settings={"role": ..., "app.dormitory_id": str(lis_id)}` into `pool.transaction(...)` so `set_config(..., true)` is transaction-scoped and fused into the same 1-RTT pipeline.

> [!WARNING]
> **🐼 The Panda's plan**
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

Notice we use `pgdorm.migrate` (`pgm`) for DDL operations — zero raw SQL strings even when granting permissions or creating RLS policies:

<!-- dorm:schema FrontDeskNote -->
```python title="examples/schema/ · FrontDeskNote"
class FrontDeskNote(HousekeepingTable, optimistic_lock=True):
    front_desk_note_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_id: Col[int | None] = pg.fk(Room, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dormitory_id, cls.room_id),)
```
<!-- /dorm:schema -->

<!-- dorm:code multitenancy_rls#configure_rls -->
```python title="examples/188_multitenancy_rls.py · configure_rls"
async def configure_rls(pool: pg.Pool) -> tuple[int, int]:
    await pool.create_all(*ACT1_TABLES, FrontDeskNote, RatePlan, StayQuote)
    lis, opo = await pool.all(
        pg.insert_many(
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
    tenant_id = pg.cast(
        pg.func("current_setting", "app.dormitory_id", True, returns=str), "bigint", returns=int
    )
    # Typed DDL ops: grant schema privileges, FORCE RLS, and bind policy to `app.dormitory_id`.
    note_schema = FrontDeskNote.__pg_schema__ or "public"
    await pgm.apply_ddl(
        pool,
        pgm.grant_schema(note_schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.SCHEMA_USAGE),
        pgm.grant_schema(note_schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_TABLES),
        pgm.grant_schema(note_schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_SEQUENCES),
        pgm.enable_rls(FrontDeskNote, force=True),
        pgm.create_policy(
            FrontDeskNote,
            name="dorm_isolation",
            using=FrontDeskNote.dormitory_id == tenant_id,
            with_check=FrontDeskNote.dormitory_id == tenant_id,
        ),
        schema=note_schema,
    )
    return lis.dormitory_id, opo.dormitory_id
```
<!-- /dorm:code -->

**What just happened**

- `pgm.enable_rls(FrontDeskNote, force=True)` turns on Row-Level Security **and** `FORCE ROW LEVEL SECURITY` so even the table owner obeys the policy when assuming `pgdorm_rls_user` (`NOBYPASSRLS`).
- `pgm.create_policy(...)` defines both `USING` (filters reads/updates/deletes) and `WITH CHECK` (rejects cross-tenant inserts/updates) against PostgreSQL's `current_setting('app.dormitory_id', true)::bigint`.
- Putting the tenant key (`dormitory_id`) first in the composite index `pg.Index(cls.dormitory_id, cls.room_id)` lets PostgreSQL serve RLS-filtered queries straight from the index.

## 2. Fuse `local_settings` into 1-RTT transactions

Now Lisbon and Porto run the **exact same unfiltered `pg.select(FrontDeskNote)`** — and PostgreSQL guarantees each city only ever sees and writes its own rows:

<!-- dorm:code multitenancy_rls#exercise_tenant_isolation -->
```python title="examples/188_multitenancy_rls.py · exercise_tenant_isolation" hl_lines="15 33 41 55"
async def exercise_tenant_isolation(pool: pg.Pool, lis_id: int, opo_id: int) -> None:
    # `local_settings` fuses `BEGIN` + `set_config(..., true)` + DML + `COMMIT` in 1 RTT
    # and stays 100% safe under PgBouncer transaction pooling (settings reset at COMMIT).
    async with (
        pool.trace() as tr,
        pool.transaction(local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)}) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.add(
            pg.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=lis_id, message="Extra peanuts for Jumbo")
            )
        )
    print(f"Lisbon write fused with set_config in {tr.rtts} RTT")
    # => Lisbon write fused with set_config in 1 RTT

    async with pool.transaction(
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(opo_id)}
    ) as tx:
        await tx.execute(
            pg.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=opo_id, message="Warm mud bath for Bram")
            )
        )

    # Lisbon front desk sees ONLY Lisbon rows; Porto sees ONLY Porto rows.
    async with pool.transaction(
        read_only=True,
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)},
    ) as tx_lis:
        lis_notes = await tx_lis.all(pg.select(FrontDeskNote))
    print("Lisbon sees:", [(n.dormitory_id, n.message) for n in lis_notes])
    # => Lisbon sees: [(1, 'Extra peanuts for Jumbo')]

    async with pool.transaction(
        read_only=True,
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(opo_id)},
    ) as tx_opo:
        opo_notes = await tx_opo.all(pg.select(FrontDeskNote))
    print("Porto sees:", [(n.dormitory_id, n.message) for n in opo_notes])
    # => Porto sees: [(2, 'Warm mud bath for Bram')]

    # Cross-tenant write attempt is blocked by PostgreSQL RLS WITH CHECK (SQLSTATE 42501).
    try:
        async with pool.transaction(
            local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)}
        ) as tx_bad:
            await tx_bad.execute(
                pg.insert(FrontDeskNote).values(
                    FrontDeskNote(dormitory_id=opo_id, message="Sneaky cross-tenant note")
                )
            )
    except pg.PostgresError as err:
        print(f"cross-tenant insert blocked by RLS: sqlstate={err.sqlstate}")
        # => cross-tenant insert blocked by RLS: sqlstate=42501
```
<!-- /dorm:code -->

**What just happened**

- `pool.transaction(local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)})` compiles `set_config('role', $1, true)` and `set_config('app.dormitory_id', $2, true)`. The `true` flag means **transaction-local** (`SET LOCAL`): the moment `COMMIT` or `ROLLBACK` runs, PostgreSQL resets every setting automatically — 100% safe for Rocco's transaction pooler!
- Fused with `tx.pipeline(commit=True)`, `BEGIN` + `set_config` + `INSERT` + `COMMIT` all cross the wire in **1 RTT** (`tr.rtts == 1`).
- Reading `pg.select(FrontDeskNote)` with **no `.where(...)` clause at all** returns only Lisbon's note for Lisbon and only Porto's note for Porto.
- When Lisbon attempts to insert a row tagged `dormitory_id=opo_id`, PostgreSQL's `WITH CHECK` policy rejects it with SQLSTATE `42501` (`insufficient_privilege`).

> [!TIP]
> **🦀 Ferris' basement: PgBouncer transaction-pooling hygiene**
>
> When connecting through PgBouncer (`Pool.connect(..., pool_mode=pg.enums.PoolMode.TRANSACTION)`), pgdorm automatically omits startup `options` (which would otherwise trigger `08P01` protocol errors), supports `prepared_statements=False` when proxies disable prepared statements, and ensures `local_settings=` always uses `set_config(..., true)` inside the transaction so no session state ever leaks between pooled tenants.

## 3. Tenant-safe references: composite keys with `SET NULL (column)`

Row-level security hides rows, but a foreign key could still point across tenants. A `StayQuote` therefore cites a `RatePlan` through the composite key `(dormitory_id, rate_plan_id)`, which can only match a plan of the quote's own dormitory:

<!-- dorm:schema RatePlan, StayQuote -->
```python title="examples/schema/ · RatePlan, StayQuote"
class RatePlan(FrontDeskTable):
    """A dormitory's own named price plan; `(dormitory_id, rate_plan_id)` keys tenant-safe refs."""

    rate_plan_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    name: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.dormitory_id, cls.rate_plan_id),)


class StayQuote(FrontDeskTable):
    """A price quoted to a guest; it can only cite its own dormitory's plans.

    Retiring a plan clears just `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`), so the quote
    keeps its NOT NULL `dormitory_id` and never leaks across tenants.
    """

    stay_quote_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    rate_plan_id: Col[int | None] = pg.col(default=None)
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.dormitory_id, cls.rate_plan_id),
                ref_cols=(RatePlan.dormitory_id, RatePlan.rate_plan_id),
                on_delete=pg.SetNull(cls.rate_plan_id),
            ),
        )
```
<!-- /dorm:schema -->

<!-- dorm:code multitenancy_rls#tenant_safe_rate_plans -->
```python title="examples/188_multitenancy_rls.py · tenant_safe_rate_plans" hl_lines="32 41"
async def tenant_safe_rate_plans(pool: pg.Pool, lis_id: int, opo_id: int) -> None:
    # A quote cites a plan through the composite FK (dormitory_id, rate_plan_id) -> rate_plan,
    # so Lisbon can only ever quote Lisbon's own plans.
    lis_plan, opo_plan = await pool.all(
        pg.insert_many(
            RatePlan,
            [
                RatePlan(dormitory_id=lis_id, name="Lisbon Summer"),
                RatePlan(dormitory_id=opo_id, name="Porto Winter"),
            ],
        ).returning(RatePlan)
    )
    jumbo = await pool.one(
        pg.insert(Guest)
        .values(Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Savanna"))
        .returning(Guest)
    )

    def quote(plan: RatePlan) -> StayQuote:
        return StayQuote(
            dormitory_id=lis_id,
            guest_id=jumbo.guest_id,
            rate_plan_id=plan.rate_plan_id,
            nightly_price=Decimal("240.00"),
        )

    summer = await pool.one(pg.insert(StayQuote).values(quote(lis_plan)).returning(StayQuote))
    try:
        await pool.execute(pg.insert(StayQuote).values(quote(opo_plan)))
    except pg.ForeignKeyViolationError:
        print("Lisbon cannot quote Porto's plan")
        # => Lisbon cannot quote Porto's plan

    # Retiring a plan clears only `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`); the quote
    # keeps its NOT NULL `dormitory_id` instead of being deleted or orphaned across tenants.
    await pool.execute(pg.delete(RatePlan).where(RatePlan.rate_plan_id == lis_plan.rate_plan_id))
    kept = await pool.one(
        pg.select(StayQuote).where(StayQuote.stay_quote_id == summer.stay_quote_id)
    )
    print(f"quote kept for dormitory {kept.dormitory_id}, plan now {kept.rate_plan_id}")
    # => quote kept for dormitory 1, plan now None
```
<!-- /dorm:code -->

**What just happened**

- Quoting Porto's plan from a Lisbon quote failed with `ForeignKeyViolationError`, because no `rate_plan` row has Lisbon's `dormitory_id` together with Porto's `rate_plan_id`.
- `pg.SetNull(cls.rate_plan_id)` compiled to PostgreSQL's `ON DELETE SET NULL (rate_plan_id)`. Retiring the plan cleared only the plan reference. A plain `SET NULL` would also have nulled the NOT NULL `dormitory_id` and failed.

## What PostgreSQL actually received

<!-- dorm:wire multitenancy_rls -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 73 statements in 23 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 35 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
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
COMMIT;

-- ── round trip 2 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, ord)
ORDER BY u.ord
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 2 rows

-- ── round trip 3 ──
GRANT USAGE ON SCHEMA housekeeping TO pgdorm_rls_user;

-- ── round trip 4 ──
GRANT ALL ON ALL TABLES IN SCHEMA housekeeping TO pgdorm_rls_user;

-- ── round trip 5 ──
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA housekeeping TO pgdorm_rls_user;

-- ── round trip 6 ──
ALTER TABLE housekeeping.front_desk_note
  ENABLE ROW LEVEL SECURITY;

-- … 33 more statements in examples/__wire__/multitenancy_rls.sql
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
> Look at `round trip 1` in the wire transcript above. Notice how `BEGIN`, the `set_config` calls, the `INSERT`, and `COMMIT` all travel in one flush. What would happen if a developer forgot `local_settings={"app.dorm_code": ...}` completely? (Hint: `current_setting('app.dorm_code', true)` returns `NULL`, and `dorm_code = NULL` is never true — fail-closed!)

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
