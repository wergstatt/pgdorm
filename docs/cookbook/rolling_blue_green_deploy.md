# Rolling Blue/Green Deploy & Object Mirror

**Problem:** During a zero-downtime Kubernetes or blue/green rollout, **green** pods boot first and apply the latest expand-phase migration (`m2`). While traffic drains, an older **blue** pod restarts with only `[m1]` in its image. By default, strict history verification rejects the older pod to prevent accidental schema divergence — and meanwhile, your CI pipeline must guarantee that live programmable SQL objects (functions, views, materialized views, triggers) match the canonical on-disk SQL mirror checked into Git.

---

## Architecture at a glance

- **`MigrationApp(schemas=(...), tables=..., views=..., migrations_dir=...)`** binds your managed schemas, tables, views, and migration directory into one deployable unit.
- **`upgrade_schema(..., allow_newer_migrations=True)`** permits older blue pods to boot cleanly when PostgreSQL already has newer applied migrations (`m2`), while still rejecting divergent or tampered histories.
- **`sync_object_mirror` & `check_object_mirror`** (and the matching `pgdorm objects sync` / `pgdorm objects check` CLI subcommands) keep `<migrations_dir>/objects/<schema>/{functions,views,triggers}/` in deterministic sync with live PostgreSQL.

---

## 1. Define the `MigrationApp` and run the blue/green rollout

<!-- dorm:code cookbook_rolling_blue_green_deploy#run_blue_green_deploy -->
```python title="examples/cookbook_rolling_blue_green_deploy.py · run_blue_green_deploy" hl_lines="15 24 33 41 68"
async def run_blue_green_deploy(pool: pg.Pool) -> None:
    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    # 1. Green pod applies baseline (m1) and expand-phase (m2) versioned migrations.
    await pool.create_all(*DEPLOY_TABLES, *DEPLOY_VIEWS)
    desk_snap = await pgm.introspect_schema(pool, "desk")
    m1 = pgm.Migration(version="20260801_000001", title="baseline_dormitory_v1", ops=())
    m2 = pgm.Migration(version="20260802_000002", title="expand_folio_views_v2", ops=())
    applied = await pgm.upgrade_schema(
        pool, [m1, m2], schema=schema_name, policy=pgm.MigrationPolicy(schemas=APP.schemas)
    )
    print(f"green pod applied={[m.title for m in applied]}")
    # => green pod applied=['baseline_dormitory_v1', 'expand_folio_views_v2']

    # 2. Blue pod booting with [m1] fails strictly, then succeeds with allow_newer_migrations=True.
    try:
        await pgm.upgrade_schema(
            pool, [m1], schema=schema_name, policy=pgm.MigrationPolicy(schemas=APP.schemas)
        )
    except pgm.HistoryDivergenceError:
        print("blue pod strict check: blocked by HistoryDivergenceError")
        # => blue pod strict check: blocked by HistoryDivergenceError

    rolled = await pgm.upgrade_schema(
        pool,
        [m1],
        schema=schema_name,
        policy=pgm.MigrationPolicy(schemas=APP.schemas, allow_newer_migrations=True),
    )
    print(f"blue pod allow_newer_migrations=True: applied={len(rolled)} (safe rolling boot)")
    # => blue pod allow_newer_migrations=True: applied=0 (safe rolling boot)

    # 3. Sync & verify the canonical SQL object mirror via both Python API and pgdorm CLI.
    with tempfile.TemporaryDirectory() as tmp:
        mirror_dir = Path(tmp)
        api_sync = pgm.sync_object_mirror(desk_snap, mirror_dir)
        api_chk = pgm.check_object_mirror(desk_snap, mirror_dir)
        print(f"python mirror: written={len(api_sync.written)} in_sync={api_chk.in_sync}")
        # => python mirror: written=7 in_sync=True

        cli_dir = Path(tmp) / "cli_mirror"
        common = (
            "--dsn",
            dsn,
            "--schema",
            schema_name,
            "--dir",
            str(cli_dir),
            "--app",
            f"{__name__}:APP",
            "--json",
        )
        buf_sync = io.StringIO()
        with contextlib.redirect_stdout(buf_sync):
            rc_sync = await pgm.run_cli(["objects", "sync", *common])
        sync_payload = json.loads(buf_sync.getvalue())

        buf_chk = io.StringIO()
        with contextlib.redirect_stdout(buf_chk):
            rc_chk = await pgm.run_cli(["objects", "check", *common])
        chk_payload = json.loads(buf_chk.getvalue())
        print(
            f"cli objects sync rc={rc_sync} written={len(sync_payload['written'])} | "
            f"objects check rc={rc_chk} in_sync={chk_payload['in_sync']}"
        )
        # => cli objects sync rc=0 written=7 | objects check rc=0 in_sync=True
```
<!-- /dorm:code -->

---

## 2. CLI workflow for CI / CD gates

In CI and deployment pipelines, run the mirror commands directly via the `pgdorm` CLI:

```bash
# Refresh the canonical SQL object mirror after applying migrations
pgdorm objects sync --dsn "$DATABASE_URL" --app my_app.migrations:APP --dir migrations

# Fail the build (exit code 2) if live views, functions, or triggers drift from Git
pgdorm objects check --dsn "$DATABASE_URL" --app my_app.migrations:APP --dir migrations
```

See the [CLI Reference](../reference/cli.md#objects-sync) for `--json` and `--no-prune` flags.

---

## Live wire transcript

<!-- dorm:wire cookbook_rolling_blue_green_deploy -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 119 statements in 20 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT current_schema();
-- → 1 row

-- ── round trip 2 · 50 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE OR REPLACE FUNCTION desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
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
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix_hmmggazq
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
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_otcfelss
  ON desk.guest USING gin ((desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON desk.guest (loyalty_tier_type_id);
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

  CONSTRAINT pk_pqoixbdn PRIMARY KEY (booking_id),
  CONSTRAINT uq_jdwdrdoy UNIQUE (reference_code),
  CONSTRAINT fk_kmdrxfhm FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_txdzmfwe FOREIGN KEY (primary_guest_id)
    REFERENCES desk.guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk_ehvcwbxj FOREIGN KEY (booking_status_type_id)
    REFERENCES core.booking_status_type (booking_status_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_yvntgxmo FOREIGN KEY (booking_channel_type_id)
    REFERENCES core.booking_channel_type (booking_channel_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ypybwupj
  ON desk.booking (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_anoydxhl
  ON desk.booking (primary_guest_id);
CREATE INDEX IF NOT EXISTS ix_mlojkudg
  ON desk.booking (booking_status_type_id);
CREATE INDEX IF NOT EXISTS ix_tzapozhe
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

  CONSTRAINT pk_xhzdjgew PRIMARY KEY (payment_id),
  CONSTRAINT fk_ecitomuj FOREIGN KEY (payment_method_type_id)
    REFERENCES core.payment_method_type (payment_method_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_glkhjuul FOREIGN KEY (booking_id)
    REFERENCES desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT ck_yyagstqt CHECK ("payment_method_type_id" <> 1 OR ("card_last4" IS NOT NULL AND "iban" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK ("payment_method_type_id" <> 2 OR ("iban" IS NOT NULL AND "card_last4" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_lzbeeoik CHECK ("payment_method_type_id" <> 3 OR ("voucher_code" IS NOT NULL AND "card_last4" IS NULL AND "iban" IS NULL)),
  CONSTRAINT ck_atygaxke CHECK ("payment_method_type_id" IN (1, 2, 3))
);
CREATE INDEX IF NOT EXISTS ix_wiytzcyc
  ON desk.payment (payment_method_type_id);
CREATE INDEX IF NOT EXISTS ix_jxncxkqt
  ON desk.payment (booking_id);
CREATE OR REPLACE VIEW desk.dormitory_headcount AS
SELECT dormitory_id, count(booking_id) AS booking_count
FROM desk.booking
GROUP BY dormitory_id;
COMMENT ON VIEW desk.dormitory_headcount IS 'Active booking headcount per dormitory.';
CREATE MATERIALIZED VIEW desk.dormitory_revenue AS
SELECT booking.dormitory_id, count(payment.payment_id) AS payment_count, sum(payment.amount) AS total_revenue
FROM desk.booking
JOIN desk.payment USING (booking_id)
GROUP BY booking.dormitory_id
WITH DATA;
CREATE UNIQUE INDEX IF NOT EXISTS ix_ezptwghz
  ON desk.dormitory_revenue (dormitory_id);
COMMENT ON MATERIALIZED VIEW desk.dormitory_revenue IS 'Materialized payment revenue rollup per dormitory.';
CREATE OR REPLACE FUNCTION desk.immutable_reference_code_created_at_booking()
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
  BEFORE UPDATE ON desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION desk.immutable_reference_code_created_at_booking();
CREATE OR REPLACE FUNCTION desk.stamp_updated_at_booking()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_stamp_updated_at
  BEFORE INSERT OR UPDATE ON desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION desk.stamp_updated_at_booking();
COMMIT;

-- … 68 more statements in examples/__wire__/cookbook_rolling_blue_green_deploy.sql
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Disputed Folio Archival](disputed_folio_archival.md) | [Occupancy Gaps & Percentiles →](occupancy_gaps_and_windows.md) |
<!-- /dorm:nav -->
