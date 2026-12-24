# Rolling Blue/Green Deploy

**Problem:** During a zero-downtime Kubernetes or blue/green rollout, **green** pods boot first and apply the latest expand-phase migration (`m2`). While traffic drains, an older **blue** pod restarts with only `[m1]` in its image. By default, strict history verification rejects the older pod to prevent accidental schema divergence — and meanwhile, your CI pipeline must verify that the live PostgreSQL catalog still matches the applied ledger.

---

## Architecture at a glance

- **`MigrationApp(registry, migrations_dir=...)`** binds your managed schemas, tables, and migration directory into one deployable unit.
- **`upgrade_schema(..., allow_newer_migrations=True)`** permits older blue pods to boot cleanly when PostgreSQL already has newer applied migrations (`m2`), while still rejecting divergent or tampered histories.
- **`check_drift(...)` & `pgdorm drift --json`** verify live PostgreSQL catalog parity against your typed schema registry in both Python and CI gates.

---

## 1. Run the blue/green rollout and drift check

<!-- dorm:code cookbook_rolling_blue_green_deploy#run_blue_green_deploy -->
```python title="examples/cookbook_rolling_blue_green_deploy.py · run_blue_green_deploy" hl_lines="12 21 30 35 51"
async def run_blue_green_deploy(pool: pgd.Pool) -> None:
    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)

    # 1. Green pod provisions the schema and records baseline (m1) + expand-phase (m2) migrations.
    await pool.create_all(DEPLOY_REGISTRY)
    m1 = pgdm.Migration(version="20260801_000001", title="baseline_dormitory_v1", ops=())
    m2 = pgdm.Migration(version="20260802_000002", title="expand_folio_v2", ops=())
    applied = await pgdm.upgrade_schema(
        pool, [m1, m2], schema="desk", policy=pgdm.MigrationPolicy(schemas=APP.schemas)
    )
    print(f"green pod applied={[m.title for m in applied]}")
    # => green pod applied=['baseline_dormitory_v1', 'expand_folio_v2']

    # 2. Blue pod booting with [m1] fails strictly, then succeeds with allow_newer_migrations=True.
    try:
        await pgdm.upgrade_schema(
            pool, [m1], schema="desk", policy=pgdm.MigrationPolicy(schemas=APP.schemas)
        )
    except pgdm.HistoryDivergenceError:
        print("blue pod strict check: blocked by HistoryDivergenceError")
        # => blue pod strict check: blocked by HistoryDivergenceError

    rolled = await pgdm.upgrade_schema(
        pool,
        [m1],
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=APP.schemas, allow_newer_migrations=True),
    )
    print(f"blue pod allow_newer_migrations=True: applied={len(rolled)} (safe rolling boot)")
    # => blue pod allow_newer_migrations=True: applied=0 (safe rolling boot)

    # 3. Verify live database parity via both Python API and `pgdorm drift --json`.
    api_drift = await pgdm.check_drift(pool, tables=DEPLOY_REGISTRY, schema="desk")
    print(f"python drift check: in_sync={api_drift.in_sync}")
    # => python drift check: in_sync=True

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = await pgdm.run_cli(
            [
                "drift",
                "--dsn",
                dsn,
                "--app",
                f"{__name__}:APP",
                "--json",
            ]
        )
    payload = json.loads(buf.getvalue())
    print(f"cli drift rc={rc} in_sync={payload['in_sync']}")
    # => cli drift rc=3 in_sync=True
```
<!-- /dorm:code -->

> [!NOTE]
> **Why `pgdorm drift` prints `rc=3` here:** `pgdorm drift` returns exit code `0` when a baseline exists and `in_sync` is `True`, `2` when live schema state has drifted, and `3` when no baseline has been recorded yet. In CI, call `pgdm.baseline_schema(...)` (or `pgdorm baseline`) once during initial provisioning so subsequent `pgdorm drift` checks return `0` on success.

---

## 2. CLI workflow for CI / CD gates

In CI and deployment pipelines, run the migration and drift checks directly via the `pgdorm` CLI:

```bash
# Apply pending versioned migrations during a rolling deploy
pgdorm migration upgrade --dsn "$DATABASE_URL" --app my_app.migrations:APP

# Fail the build if live PostgreSQL catalog state drifted from the ledger
pgdorm drift --dsn "$DATABASE_URL" --app my_app.migrations:APP
```

See the [CLI Reference](../reference/cli.md) for `--json` and safety flags.

---

## Live wire transcript

<!-- dorm:wire cookbook_rolling_blue_green_deploy -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 99 statements in 15 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 41 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__species_type__vjlybv PRIMARY KEY (species_type_id),
  CONSTRAINT uq__species_type__code__gctsly UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__room_category_type__isqnmx PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq__room_category_type__code__wzwrdd UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__loyalty_tier_type__moaweh PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq__loyalty_tier_type__code__jharcz UNIQUE (code)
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

  CONSTRAINT pk__region__rjsydu PRIMARY KEY (region_id),
  CONSTRAINT uq__region__code__mkysho UNIQUE (code),
  CONSTRAINT fk__region__parent_region_id__region__czwvpl FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix__region__parent_region_id__oplurk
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

  CONSTRAINT pk__dormitory__urpuwo PRIMARY KEY (dormitory_id),
  CONSTRAINT uq__dormitory__code__ivjxbp UNIQUE (code),
  CONSTRAINT fk__dormitory__region_id__region__hemmic FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix__dormitory__region_id__injmsx
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS ops.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk__room__firfkj PRIMARY KEY (room_id),
  CONSTRAINT uq__room__dormitory_id__number__shlxfd UNIQUE (dormitory_id, number),
  CONSTRAINT fk__room__dormitory_id__dormitory__jwckua FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__room__room_category_type_id__room_category_type__bychcy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck__room__max_weight_kg_500__zbetsi CHECK (max_weight_kg >= 500),
  CONSTRAINT ck__room__max_guests_between_1_and_8__pudrvr CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix__room__dormitory_id__room_category_type_id__cgjpzw
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix__room__room_category_type_id__hmmgga
  ON ops.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS desk.guest (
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
  reinforced_floor BOOLEAN NOT NULL DEFAULT false,
  extra_peanuts BOOLEAN NOT NULL DEFAULT false,
  mud_bath_access BOOLEAN NOT NULL DEFAULT false,
  pillow TEXT,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk__guest__wseerm PRIMARY KEY (guest_id),
  CONSTRAINT uq__guest__public_id__nrhxil UNIQUE (public_id),
  CONSTRAINT uq__guest__email__euqhjq UNIQUE (email),
  CONSTRAINT fk__guest__species_type_id__species_type__tfsdyn FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk__guest__loyalty_tier_type_id__loyalty_tier_type__gxlavu FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix__guest__last_name__guest_id__hlopfa
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix__guest__expr_c6518059__qfsnvx
  ON desk.guest USING gin ((lower(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix__guest__species_type_id__ebqgez
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix__guest__loyalty_tier_type_id__zklspg
  ON desk.guest (loyalty_tier_type_id);
COMMENT ON TABLE desk.guest IS 'Registered elephant guests across all dormitories.';
COMMENT ON COLUMN desk.guest.email IS 'Primary contact email for booking confirmations.';
CREATE TABLE IF NOT EXISTS core.booking_status_type (
  booking_status_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__booking_status_type__tvoond PRIMARY KEY (booking_status_type_id),
  CONSTRAINT uq__booking_status_type__code__dqtlqy UNIQUE (code)
);
INSERT INTO core.booking_status_type (booking_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT (booking_status_type_id) DO NOTHING;
-- → 5 affected
CREATE TABLE IF NOT EXISTS core.booking_channel_type (
  booking_channel_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__booking_channel_type__syomxy PRIMARY KEY (booking_channel_type_id),
  CONSTRAINT uq__booking_channel_type__code__ejhlwk UNIQUE (code)
);
INSERT INTO core.booking_channel_type (booking_channel_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (booking_channel_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS core.payment_method_type (
  payment_method_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__payment_method_type__glwwvi PRIMARY KEY (payment_method_type_id),
  CONSTRAINT uq__payment_method_type__code__wvevhs UNIQUE (code)
);
INSERT INTO core.payment_method_type (payment_method_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (payment_method_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS desk.booking (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk__booking__pqoixb PRIMARY KEY (booking_id),
  CONSTRAINT uq__booking__reference_code__jdwdrd UNIQUE (reference_code),
  CONSTRAINT fk__booking__dormitory_id__dormitory__kmdrxf FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__booking__primary_guest_id__guest__txdzmf FOREIGN KEY (primary_guest_id)
    REFERENCES desk.guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk__booking__booking_status_type_id__booking_status_ty___ehvcwb FOREIGN KEY (booking_status_type_id)
    REFERENCES core.booking_status_type (booking_status_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk__booking__booking_channel_type_id__booking_channel___yvntgx FOREIGN KEY (booking_channel_type_id)
    REFERENCES core.booking_channel_type (booking_channel_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix__booking__dormitory_id__ypybwu
  ON desk.booking (dormitory_id);
CREATE INDEX IF NOT EXISTS ix__booking__primary_guest_id__anoydx
  ON desk.booking (primary_guest_id);
CREATE INDEX IF NOT EXISTS ix__booking__booking_status_type_id__mlojku
  ON desk.booking (booking_status_type_id);
CREATE INDEX IF NOT EXISTS ix__booking__booking_channel_type_id__tzapoz
  ON desk.booking (booking_channel_type_id);
CREATE TABLE IF NOT EXISTS desk.payment (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10, 2) NOT NULL,
  paid_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT pk__payment__xhzdjg PRIMARY KEY (payment_id),
  CONSTRAINT fk__payment__payment_method_type_id__payment_method_ty___ecitom FOREIGN KEY (payment_method_type_id)
    REFERENCES core.payment_method_type (payment_method_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk__payment__booking_id__booking__glkhju FOREIGN KEY (booking_id)
    REFERENCES desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT ck__payment__payment_method_type_id_1_or_card_last4_is___yyagst CHECK ("payment_method_type_id" <> 1 OR ("card_last4" IS NOT NULL AND "iban" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck__payment__payment_method_type_id_2_or_iban_is_not_n___ryntga CHECK ("payment_method_type_id" <> 2 OR ("iban" IS NOT NULL AND "card_last4" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck__payment__payment_method_type_id_3_or_voucher_code___lzbeeo CHECK ("payment_method_type_id" <> 3 OR ("voucher_code" IS NOT NULL AND "card_last4" IS NULL AND "iban" IS NULL)),
  CONSTRAINT ck__payment__payment_method_type_id_in_1_2_3__atygax CHECK ("payment_method_type_id" IN (1, 2, 3))
);
CREATE INDEX IF NOT EXISTS ix__payment__payment_method_type_id__wiytzc
  ON desk.payment (payment_method_type_id);
CREATE INDEX IF NOT EXISTS ix__payment__booking_id__jxncxk
  ON desk.payment (booking_id);
COMMIT;

-- … 58 more statements in examples/__wire__/cookbook_rolling_blue_green_deploy.sql
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Disputed Folio Archival](disputed_folio_archival.md) | [Occupancy Gaps & Percentiles →](occupancy_gaps_and_windows.md) |
<!-- /dorm:nav -->
