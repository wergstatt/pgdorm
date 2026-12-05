# Field Note 1 — The Phantom Guestbook

<!-- dorm:hero -->
**Field Notes · Design & Internals** · 🕛 Post-Launch · 14:30 · ⏱ 13 min read · 🥜🥜🥜🥜◌

`Patch[T]` · `RETURNING OLD/NEW` · `currval() 1-RTT` · `by_name=True` · `__slots__`

▶ Run it yourself: [`examples/193_uow_and_identity_map.py`](../../examples/193_uow_and_identity_map.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 14:30. The lobby is quiet for once. Maya leans over the server-room railing with a printed ORM textbook under her arm.*
>
> **👩‍💻 Maya (worried):** Ferris, I just finished reading the classic ORM architecture chapters — Identity Maps, Unit of Work, `AsyncSession.flush()`. Did we take a shortcut by skipping all of that?
>
> **🦀 Ferris (neutral):** Fair question. Classic Unit-of-Work ORMs like SQLAlchemy's `Session` solve a real problem — mutating sprawling object graphs in RAM. We didn't forget them; we made the opposite bet.
>
> **👩‍💻 Maya (happy):** Show me on our actual hostel tables. Same four shifts, side by side.

## Two schools of ORM design

When engineers say "ORM", they often conflate two fundamentally different architectures:

- **Stateful object-graph ORMs** (SQLAlchemy ORM `Session`, Hibernate, Entity Framework) maintain an **Identity Map** (`(Table, pk) → single Python object`) and a **Unit of Work** (dirty-tracking every attribute write on `_sa_instance_state` so `session.commit()` diffs RAM and flushes SQL in foreign-key order). *(Among Python ORMs in our [Benchmarks](../benchmarks/index.md), only SQLAlchemy 2 / SQLModel implement a true Identity Map + Unit of Work; Django, Tortoise, Piccolo, and Peewee do not.)*
- **Explicit, data-first ORMs** (`pgdorm`, Drizzle, Kysely, `jOOQ`, `Diesel`) treat hydrated rows as lightweight, detached values (`__slots__`) and model every write as an explicit, set-based PostgreSQL command.

Below are four everyday shifts at **The Elephant Dormitory** comparing **SQLAlchemy 2 (`AsyncSession`)** and **`pgdorm`** head-to-head against live PostgreSQL. Every `pgdorm` snippet is extracted directly from our runnable example, and every SQLAlchemy 2 claim is verified against the same PostgreSQL instance in [`test_field_notes_uow.py`](../../tests/integration/docs/test_field_notes_uow.py).

---

## 1. The masked receipt — silent writes vs. explicit `Patch[T]`

Pip stops by the front desk asking for a redacted receipt (`p***@borneo.org`) for her expense report. A display helper mutates `guest.email` on the hydrated object inside an open transaction block, and later the desk saves Pip's new phone number.

**In `pgdorm` (stateless · explicit `Patch[T]`):**

<!-- dorm:code uow_and_identity_map#masked_receipt_without_silent_write -->
```python title="examples/193_uow_and_identity_map.py · masked_receipt_without_silent_write" hl_lines="11 20"
async def masked_receipt_without_silent_write(pool: pg.Pool, guest_id: int) -> None:
    # 1. Hydrated models are detached __slots__ values: formatting or mutating a local
    #    display copy never schedules a hidden UPDATE on commit.
    async with pool.trace() as tr_read:
        pip = await pool.get(Guest, guest_id)
    assert pip is not None

    async with pool.trace() as tr_preview, pool.transaction():
        pip.email = f"{pip.email[0]}***@{pip.email.split('@', 1)[1]}"
    print(f"preview={pip.email} (db_writes={tr_preview.statement_count}, reads={tr_read.rtts} RTT)")
    # => preview=p***@borneo.org (db_writes=0, reads=1 RTT)

    # 2. Writes are explicit commands: Patch[Guest] carries only the dirty column in 1 RTT.
    patch = pg.Patch(Guest, phone="+60 88 555 019")
    async with pool.trace() as tr_write:
        updated = await pool.one(
            pg.update(Guest).patch(patch).where(Guest.guest_id == guest_id).returning(Guest)
        )
    print(f"persisted email={updated.email} phone={updated.phone} ({tr_write.rtts} RTT)")
    # => persisted email=pip@borneo.org phone=+60 88 555 019 (1 RTT)
```
<!-- /dorm:code -->

**In SQLAlchemy 2 (`AsyncSession` · Unit of Work):**

<!-- dorm:foreign reason="Upstream SQLAlchemy 2 AsyncSession comparison" -->
```python title="SQLAlchemy 2 · attached mutation persists on commit()"
async with session_factory() as s, s.begin():
    sa_pip = await s.get(SaGuest, pip_id)
    # Mutating an attached ORM instance marks `_sa_instance_state` dirty:
    # unless you remembered to `expunge()` or copy first, commit() silently
    # executes `UPDATE fn_guest SET email = 'p***@borneo.org' ...`!
    sa_pip.email = f"{sa_pip.email[0]}***@{sa_pip.email.split('@', 1)[1]}"
```
<!-- /dorm:foreign -->

**What just happened**

- Because `pgdorm` models carry **no** `_sa_instance_state` dirty tracker, changing `pip.email` on a Python object inside `pool.transaction()` executes **0 statements** (`db_writes=0`). Accidental "action at a distance" writes cannot happen.
- Persisting a change requires an explicit command (`pg.Patch(Guest, phone=...)` → `pg.update(Guest).patch(patch)`), which sends only the single dirty column in **1 RTT** while leaving `email` untouched:

<!-- dorm:sql uow_and_identity_map match='SET phone' -->
```sql
-- captured live from PostgreSQL · examples/__wire__/uow_and_identity_map.sql
UPDATE front_desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
```
<!-- /dorm:sql -->

---

## 2. Two desks, one elephant — Identity Map aliasing vs. `RETURNING OLD/NEW`

<!-- dorm:comic scene=lobby -->
> *14:40. Both the check-in desk and the loyalty kiosk look up Jumbo while PostgreSQL awards him 250 peanut points and updates his surname.*
>
> **🐘 Jumbo (happy):** Two hundred and fifty peanuts! Does the lobby screen show my new full name right away?
>
> **🦀 Ferris (smug):** PostgreSQL already computed both the new balance and your virtual generated `full_name` on the server. One `RETURNING`, zero stale cache, zero reload `SELECT`.

In an Identity Map, loading primary key `1` twice inside a `Session` returns the **exact same Python object reference (`a is b`)**. That keeps in-memory Python mutations synchronized across helpers — but as soon as PostgreSQL computes values server-side (an atomic `peanut_points = peanut_points + 250` expression, a `GENERATED` column like `full_name`, a trigger, or a `DEFAULT`), the Identity Map copy in Python RAM is immediately **stale** until you force a `refresh()` or `expire_on_commit=True` reload query.

**In `pgdorm` (value objects · 1-RTT `RETURNING OLD/NEW`):**

<!-- dorm:code uow_and_identity_map#atomic_points_and_generated_truth -->
```python title="examples/193_uow_and_identity_map.py · atomic_points_and_generated_truth" hl_lines="7 22"
async def atomic_points_and_generated_truth(pool: pg.Pool, guest_id: int) -> None:
    # No Identity Map: two lookups yield equal, independent value objects (never aliased).
    desk_a = await pool.get(Guest, guest_id)
    desk_b = await pool.get(Guest, guest_id)
    assert desk_a is not None and desk_b is not None
    print(f"equal={desk_a == desk_b} aliased={desk_a is desk_b}")
    # => equal=True aliased=False

    # Compute the increment and virtual GENERATED full_name in PostgreSQL — returned in 1 RTT.
    async with pool.trace() as tr:
        old_pts, new_pts, full_name = await pool.one(
            pg.update(Guest)
            .set(
                last_name="Kalahari-Okavango",
                loyalty_tier_type_id=LoyaltyTier.SILVER,
                peanut_points=Guest.peanut_points + 250,
            )
            .where(Guest.guest_id == guest_id)
            .returning(pg.old(Guest.peanut_points), pg.new(Guest.peanut_points), Guest.full_name)
        )
    print(f"atomic update: {full_name} points={old_pts}->{new_pts} ({tr.rtts} RTT)")
    # => atomic update: Jumbo Kalahari-Okavango points=0->250 (1 RTT)
```
<!-- /dorm:code -->

**In SQLAlchemy 2 (`AsyncSession` · Identity Map):**

<!-- dorm:foreign reason="Upstream SQLAlchemy 2 AsyncSession Identity Map comparison" -->
```python title="SQLAlchemy 2 · Identity Map aliasing & stale server-side UPDATE"
async with session_factory() as s, s.begin():
    a = await s.get(SaGuest, jumbo_id)
    b = await s.scalar(sa.select(SaGuest).where(SaGuest.fn_guest_id == jumbo_id))
    assert a is b  # Same Python object via Identity Map

    await s.execute(
        sa.update(SaGuest)
        .where(SaGuest.fn_guest_id == jumbo_id)
        .values(peanut_points=SaGuest.peanut_points + 250)
        .execution_options(synchronize_session=False)
    )
    assert a.peanut_points == 0  # Identity Map still holds stale 0!
    await s.refresh(a)           # Extra SELECT round trip to resync
    assert a.peanut_points == 250
```
<!-- /dorm:foreign -->

**What just happened**

- `desk_a == desk_b` is `True` (value equality), while `desk_a is desk_b` is `False` (no hidden shared mutable state between call sites).
- The atomic `UPDATE … RETURNING OLD."peanut_points", NEW."peanut_points", "full_name"` returns the before/after points **and** PostgreSQL's freshly evaluated virtual `GENERATED` `full_name` in **1 RTT** — with zero stale Python cache and no follow-up `SELECT`.

<!-- dorm:sql uow_and_identity_map match='OLD.peanut_points' -->
```sql
-- captured live from PostgreSQL · examples/__wire__/uow_and_identity_map.sql
UPDATE front_desk.guest
SET
  last_name = $1,
  loyalty_tier_type_id = $2,
  peanut_points = peanut_points + $3
WHERE guest_id = $4
RETURNING OLD.peanut_points, NEW.peanut_points, full_name;
```
<!-- /dorm:sql -->

---

## 3. Checking in & charging the mud spa — UoW `flush()` vs. 1-RTT `currval()`

Bram checks in for three nights and immediately adds three opening charges (penthouse rate, glacier-mud spa pass, and roasted peanut platter).

- With a **Unit of Work**, you append `SaCharge(...)` objects onto `booking.charges` and call `s.add(booking)`. The UoW topologically sorts the foreign key automatically — **very ergonomic on deeply nested graphs** — but must round-trip `INSERT booking RETURNING booking_id` back to Python before copying the primary key onto each `SaCharge` and sending the child `INSERT`s.
- With **`pgdorm`**, `tx.pipeline(commit=True)` + `pg.currval(Booking.booking_id)` + `by_name=True` fuses `BEGIN`, the parent `Booking`, all three `Charge` rows (returning PostgreSQL's stored generated `amount`), and `COMMIT` into **one single round trip**:

**In `pgdorm` (explicit pipeline · 1 RTT):**

<!-- dorm:code uow_and_identity_map#checkin_and_charges_in_one_rtt -->
```python title="examples/193_uow_and_identity_map.py · checkin_and_charges_in_one_rtt" hl_lines="53"
async def checkin_and_charges_in_one_rtt(pool: pg.Pool, dorm_id: int, guest_id: int) -> None:
    opening = [
        OpeningCharge(
            charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
            description="Savanna penthouse (3 nights)",
            quantity=3,
            unit_price=Decimal("180.00"),
        ),
        OpeningCharge(
            charge_kind_type_id=ChargeKind.MUD_SPA,
            description="Glacier-mud spa pass",
            quantity=1,
            unit_price=Decimal("45.00"),
        ),
        OpeningCharge(
            charge_kind_type_id=ChargeKind.PEANUT_BAR,
            description="Roasted peanut platter",
            quantity=2,
            unit_price=Decimal("15.00"),
        ),
    ]

    # Explicit 1-RTT pipeline: BEGIN + parent Booking + 3 currval() Charges + COMMIT.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            pg.insert(Booking)
            .values(
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pg.Range(lower=date(2026, 10, 1), upper=date(2026, 10, 4)),
                    reference_code="FN-UOW-001",
                )
            )
            .returning(Booking)
        )
        h_charges = [
            pipe.add(
                pg.insert(Charge)
                .values(item, by_name=True, booking_id=pg.currval(Booking.booking_id))
                .returning(Charge)
            )
            for item in opening
        ]

    booking = h_booking.one()
    charges = [h.one() for h in h_charges]
    total = sum((c.amount for c in charges), Decimal("0.00"))
    print(
        f"checked in {booking.reference_code} with {len(charges)} charges "
        f"(EUR {total}) in {tr.rtts} RTT ({tr.statement_count} stmts)"
    )
    # => checked in FN-UOW-001 with 3 charges (EUR 615.00) in 1 RTT (6 stmts)
```
<!-- /dorm:code -->

**In SQLAlchemy 2 (`AsyncSession` · UoW graph `flush()`):**

<!-- dorm:foreign reason="Upstream SQLAlchemy 2 AsyncSession UoW flush comparison" -->
```python title="SQLAlchemy 2 · automatic FK topo-sort across multiple hops"
async with session_factory() as s, s.begin():
    bk = SaBooking(
        fn_guest_id=bram_id,
        reference_code="SA-UOW-001",
        check_in_on=date(2026, 10, 1),
        charges=[
            SaCharge(description="Suite", quantity=3, unit_price=Decimal("180.00")),
            SaCharge(description="Mud spa", quantity=1, unit_price=Decimal("45.00")),
            SaCharge(description="Peanuts", quantity=2, unit_price=Decimal("15.00")),
        ],
    )
    s.add(bk)
# Flush sends BEGIN -> INSERT booking RETURNING id -> INSERT charges -> COMMIT
```
<!-- /dorm:foreign -->

> [!TIP]
> **🦀 Ferris' basement: Why `asyncio` and Unit of Work clash (`MissingGreenlet`)**
>
> Object-graph ORMs expect synchronous attribute access (`booking.charges` or `booking.guest.email`) to trigger lazy `SELECT`s when a relation wasn't preloaded. Because Python's `__getattr__` cannot `await`, async UoW ORMs need greenlet bridges and throw `MissingGreenlet` whenever code touches an unloaded relationship. `pgdorm` models never perform I/O on attribute access — related rows are always fetched explicitly via `.join(...)`, `pool.split_load(...)`, or `pg.lateral_jsonb(...)`.

---

## 4. Nightly agency sync & slotted memory — set-based SQL vs. RAM diffing

When a partner feed arrives with updates for existing guests and brand-new arrivals, loading every matching row into an Identity Map just to diff fields in Python and flush updates burns both round trips and heap memory (every tracked ORM instance carries a `__dict__`, `_sa_instance_state`, weakrefs, and original-value snapshots).

In `pgdorm`, rows are pure `__slots__` objects (`hasattr(g, "__dict__") == False`, ~354 B/row in our [OLTP Read benchmark](../benchmarks/bulk-read-oltp.md)), and bulk reconciliation stays set-based in **1 RTT**:

<!-- dorm:code uow_and_identity_map#set_based_upsert_and_slotted_rows -->
```python title="examples/193_uow_and_identity_map.py · set_based_upsert_and_slotted_rows" hl_lines="37"
async def set_based_upsert_and_slotted_rows(pool: pg.Pool) -> None:
    # Set-based upsert in 1 RTT (no Identity Map preload/diff), preserving Jumbo's loyalty state.
    async with pool.trace() as tr:
        synced = await pool.all(
            pg.insert_many(
                Guest,
                [
                    Guest(
                        email="jumbo@savanna.org",
                        first_name="Jumbo",
                        last_name="Kalahari-Okavango",
                        species_type_id=Species.SAVANNA,
                        country="BW",
                        phone="+267 71 555 001",
                    ),
                    Guest(
                        email="koko@congo.org",
                        first_name="Koko",
                        last_name="Odzala",
                        species_type_id=Species.FOREST,
                        country="CG",
                    ),
                ],
            )
            .on_conflict_do_update(
                Guest.email,
                by_name=True,
                exclude=(Guest.loyalty_tier_type_id, Guest.peanut_points),
            )
            .returning(Guest)
        )
    has_dict = any(hasattr(g, "__dict__") for g in synced)
    summary = ", ".join(
        f"{g.first_name}[{g.loyalty_tier_type_id.name}:{g.peanut_points}]" for g in synced
    )
    print(f"set-based sync ({tr.rtts} RTT, __dict__={has_dict}): {summary}")
    # => set-based sync (1 RTT, __dict__=False): Jumbo[SILVER:250], Koko[CALF:0]
```
<!-- /dorm:code -->

---

## When a stateful Unit of Work *does* win

> [!NOTE]
> **💡 Maya's tip: Pick the model that fits your domain**
>
> Skipping Identity Maps and Unit of Work is an architectural trade-off, not a free lunch. A classic SQLAlchemy `Session` genuinely shines when you are maintaining a sprawling **Domain-Driven Design (DDD)** aggregate — say, an enterprise order or ERP graph of 15+ interconnected entities passed through ten pure-Python business-rule services that mutate attributes and child collections arbitrarily in memory without knowing about SQL or write ordering.
>
> For stateless HTTP/gRPC APIs, batch ETL/reverse-ETL feeds, high-concurrency PostgreSQL services behind PgBouncer, and latency-sensitive multi-statement writes, explicit commands (`Patch[T]`, `currval()` pipelines, `on_conflict_do_update(..., by_name=True)`, `pg.merge(...)`) eliminate hidden queries, accidental writes, stale caches, and per-row state-tracking overhead.

## Quick translation map

| Concern | Stateful UoW ORM (`AsyncSession`) | Explicit data-first (`pgdorm`) |
| :--- | :--- | :--- |
| **Partial updates** | Mutate `obj.phone = ...` in RAM; `flush()` diffs `_sa_instance_state` | Typed 3-state `pg.Patch[T]` (`UNSET` vs `None` vs value) → `update(T).patch(p)` |
| **Server-computed values** | `refresh()` / `expire_on_commit=True` extra `SELECT` | `RETURNING OLD/NEW` & generated columns in the same **1 RTT** |
| **Parent + child inserts** | `parent.children.append(...)`; UoW topo-sorts across multiple hops | `tx.pipeline(commit=True)` + `pg.currval(Parent.pk)` in **1 RTT** |
| **Optimistic locking** | `version_id_col` checked during `Session.flush()` | Native PostgreSQL `xmin` (`optimistic_lock=True`, `update_versioned()`) |
| **Bulk reconciliation** | Load existing rows into Identity Map → diff in Python → flush | `on_conflict_do_update(..., by_name=True)` or `pipe.stage()` + `pg.merge()` (**1 RTT**) |
| **Row memory overhead** | `__dict__` + `_sa_instance_state` + history snapshots | Bare `__slots__` (zero `__dict__`, zero tracker overhead) |

## What PostgreSQL actually received

<!-- dorm:wire uow_and_identity_map -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 96 statements in 12 round trips (captured live on PostgreSQL)</summary>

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

-- … 17 more statements in examples/__wire__/uow_and_identity_map.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Contrasted detached `__slots__` + explicit `Patch[T]` against attached Unit-of-Work silent writes
> - [x] Compared Identity Map aliasing and stale server-side updates against 1-RTT `RETURNING OLD/NEW`
> - [x] Pipelined a parent `Booking` and three `by_name=True` `Charge` rows with `pg.currval()` in 1 RTT
> - [x] Reconciled a batch set-based via `on_conflict_do_update(..., by_name=True, exclude=...)` with zero `__dict__` overhead

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/docs/test_field_notes_uow.py`](../../tests/integration/docs/test_field_notes_uow.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Architecture & Code Health](../backstage/architecture.md) | [2 · TypeTable vs. ENUM Evolution →](field_notes_type_tables_and_enums.md) |
<!-- /dorm:nav -->
