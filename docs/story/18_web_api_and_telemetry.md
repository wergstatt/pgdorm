# Chapter 18 — The Booking Desk API

<!-- dorm:hero -->
**Act V · Chapter 18** · 🕛 Launch Day · 08:00 · ⏱ 8 min read · 🥜🥜◌◌◌

`pg.Create[T]` · `pg.Patch[T]` · `pool.json()` · `pool.stats()` · `.tag()`

▶ Run it yourself: [`examples/135_web_api_and_telemetry.py`](../../examples/135_web_api_and_telemetry.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=launch -->
> *Launch Day, 08:00. The lobby doors open in one hour, and the web frontend needs `POST /guests`, `PATCH /guests/{id}`, and `GET /guests-raw`.*
>
> **🐼 Panda (smug):** Easy! Copy-paste every `Guest` column into `GuestCreate`, `GuestPatch`, and `GuestResponse` Pydantic classes! Then fetch every row as a Python object, convert it to a dict, and serialize it to JSON!
>
> **👩‍💻 Maya (smug):** Why write three copies of the same table when `pg.Create[Guest]` and `pg.Patch[Guest]` derive themselves — and Ferris can encode `/guests-raw` from wire bytes straight to JSON in Rust?

## The mission

Glue code between an ORM and a web framework is where subtle drift hides: add a column to your table, forget to add it to `GuestPatch`, and the API silently ignores it. Maya wires FastAPI directly to `pgdorm` with zero boilerplate:

1. derive validated `POST` and `PATCH` Pydantic payloads straight from `Guest` using `pg.Create[Guest]` and `pg.Patch[Guest]`,
2. encode read-heavy JSON endpoints directly from PG binary wire tuples in Rust via `pool.json()` with zero Python object hydration,
3. observe live query counts and open connections through `pool.stats()` and `.tag(...)`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Maintain parallel `GuestCreate`, `GuestUpdate`, and `GuestOut` models by hand, manually call `.model_dump(exclude_unset=True)`, and hydrate 5,000 `Guest` Python objects on `GET /guests` just to call `json.dumps(...)` on them one millisecond later.

## 1. FastAPI endpoints with `Create[T]`, `Patch[T]` and `pool.json()`

First, a tiny response shape for the `PATCH` route so we can inspect which fields were actually touched:

<!-- dorm:code web_api_and_telemetry#PatchGuestOut -->
```python title="examples/135_web_api_and_telemetry.py · PatchGuestOut"
class PatchGuestOut(BaseModel):
    full_name: str
    phone: str | None
    dirty_fields: list[str]
```
<!-- /dorm:code -->

Now build the three routes — notice `Guest` itself is both the database table **and** the FastAPI response model:

<!-- dorm:code web_api_and_telemetry#build_app -->
```python title="examples/135_web_api_and_telemetry.py · build_app"
def build_app(pool: pg.Pool) -> FastAPI:
    app = FastAPI(title="The Elephant Dormitory Desk API")

    @app.post("/guests")
    async def create_guest(body: pg.Create[Guest]) -> Guest:
        return await pool.one(
            pg.insert(Guest).values(body).returning(Guest).tag("api.create_guest")
        )

    @app.patch("/guests/{guest_id}")
    async def patch_guest(guest_id: int, body: pg.Patch[Guest]) -> PatchGuestOut:
        updated = await pool.one(
            pg.update(Guest)
            .patch(body)
            .where(Guest.guest_id == guest_id)
            .returning(Guest)
            .tag("api.patch_guest")
        )
        return PatchGuestOut(
            full_name=updated.full_name,
            phone=updated.phone,
            dirty_fields=list(body.dirty_fields()),
        )

    @app.get("/guests-raw")
    async def list_guests_raw() -> Response:
        # Encodes PG binary wire rows straight to UTF-8 JSON bytes in Rust (zero Python hydration).
        payload = await pool.json(
            pg.select(Guest).order_by(Guest.guest_id.asc()).tag("api.list_guests_raw")
        )
        return Response(content=payload, media_type="application/json")

    return app
```
<!-- /dorm:code -->

**What just happened**

- `body: pg.Create[Guest]` generates a Pydantic-validated input schema automatically, **excluding** server-generated columns (`guest_id`, `public_id`, `full_name`, `created_at`) while enforcing required fields and types.
- `body: pg.Patch[Guest]` generates a partial-update schema that tracks `body.dirty_fields()` accurately. Passing it to `pg.update(Guest).patch(body)` emits SQL `SET` clauses **only** for the keys that actually arrived in the JSON request body (distinguishing omitted fields from explicit `null`!).
- `await pool.json(pg.select(Guest)...)` executes the normal typed `SELECT`, reads PostgreSQL's binary wire rows inside Rust, and encodes them directly into ready-to-send UTF-8 JSON `bytes` for `Response(content=payload, media_type="application/json")` — skipping Python model hydration and Pydantic serialization altogether.

## 2. Exercise the API and inspect `pool.stats()`

Using `httpx.ASGITransport`, Maya exercises all three routes in-process and checks live pool telemetry:

<!-- dorm:code web_api_and_telemetry#exercise_desk_api -->
```python title="examples/135_web_api_and_telemetry.py · exercise_desk_api" hl_lines="23 32 38 43"
async def exercise_desk_api(pool: pg.Pool) -> None:
    app = build_app(pool)
    transport = httpx.ASGITransport(app=app)
    before = pool.stats()

    async with httpx.AsyncClient(transport=transport, base_url="http://dorm") as client:
        # 1. POST Create[Guest] -> validates JSON, skips identity/generated cols, returns Guest.
        r_post = await client.post(
            "/guests",
            json={
                "email": "Raja@Savanna.ORG",
                "first_name": "Raja",
                "last_name": "Ngorongoro",
                "species_type_id": int(Species.SAVANNA),
                "country": "TZ",
            },
        )
        created = r_post.json()
        print(
            f"POST /guests -> {r_post.status_code} {created['full_name']} "
            f"({created['email']}) badge={created['public_id']}"
        )
        # => POST /guests -> 200 Raja Ngorongoro (raja@savanna.org) badge=<UUIDv7>

        # 2. PATCH Patch[Guest] -> tracks exact dirty fields; omitted cols stay UNSET.
        r_patch = await client.patch(
            f"/guests/{created['guest_id']}",
            json={"phone": "+255 754 000 111"},
        )
        patched = r_patch.json()
        print(f"PATCH /guests -> dirty={patched['dirty_fields']} phone={patched['phone']}")
        # => PATCH /guests -> dirty=['phone'] phone=+255 754 000 111

        # 3. GET /guests-raw -> zero-hydration JSON bytes encoded in Rust from PG binary wire.
        r_raw = await client.get("/guests-raw")
        raw_rows = r_raw.json()
        print(f"GET /guests-raw -> {r_raw.status_code} ({len(raw_rows)} guest in wire JSON)")
        # => GET /guests-raw -> 200 (1 guest in wire JSON)

    after = pool.stats()
    delta_q = after.queries_executed - before.queries_executed
    print(f"pool telemetry: +{delta_q} queries executed, open_conns={after.connections_open}")
    # => pool telemetry: +3 queries executed, open_conns=1
```
<!-- /dorm:code -->

**What just happened**

- `"Raja@Savanna.ORG"` passed straight through `LowerEmail` on insert and returned `raja@savanna.org` plus the PostgreSQL virtual `full_name` (`Raja Ngorongoro`) and `UUIDv7` badge.
- `PATCH /guests/{id}` with `{"phone": "+255 754 000 111"}` marked **only** `dirty=['phone']`, leaving every other column untouched.
- `GET /guests-raw` returned valid UTF-8 JSON encoded in Rust directly from PostgreSQL's binary wire rows without constructing a single Python `Guest` object.
- `pool.stats()` confirmed `+3 queries executed, open_conns=1` — and every query carried its `/* op:api.* */` comment tag for `pg_stat_statements` and APM dashboards.

> [!TIP]
> **🦀 Ferris' basement: zero-hydration JSON vs typed models**
>
> Use `pool.all(...)` / `pool.one(...)` whenever your Python code needs to inspect fields, run business logic, or branch on types. Use `pool.json(...)` on read-only passthrough endpoints (like search listings or dashboards) where Python was only going to serialize the rows straight back to JSON anyway — skipping object allocation and Pydantic serialization slashes CPU time and memory pressure.

## 3. Launch pre-flight & N+1 diagnostics (`pg.doctor()` & `NPlusOnePattern`)

Before cutting over traffic, Maya wires two built-in production safeguards into her startup hook and CI smoke tests:

- **`await pg.doctor(pool, write_probe=True)`**: verifies genuine upstream PostgreSQL capabilities, wire protocol, and rolled-back `pg_temp`/`UNNEST`/`RETURNING OLD/NEW` probes in one structured `DoctorReport`.
- **`tr.n_plus_1_patterns(threshold=3)`**: groups repeated identical `ShapeHash` queries inside `pool.trace()` into structured `NPlusOnePattern` alerts so accidental N+1 loops fail CI before reaching production.

<!-- dorm:code web_api_and_telemetry#preflight_doctor_and_n_plus_one -->
```python title="examples/135_web_api_and_telemetry.py · preflight_doctor_and_n_plus_one" hl_lines="6 15"
async def preflight_doctor_and_n_plus_one(pool: pg.Pool) -> None:
    # 1. Pre-flight check: verify PG engine baseline, protocol, and rolled-back write probes.
    report = await pg.doctor(pool, write_probe=True)
    assert report.ok
    print(f"doctor pre-flight: ok={report.ok} ({len(report.checks)} checks passed)")
    # => doctor pre-flight: ok=True (13 checks passed)

    # 2. Catch an accidental N+1 query loop before launch with trace().n_plus_1_patterns().
    async with pool.trace() as tr:
        for _ in range(3):
            await pool.all(pg.select(Guest).where(Guest.email == "raja@savanna.org"))
    patterns = tr.n_plus_1_patterns(threshold=3)
    assert len(patterns) == 1
    print(f"N+1 detector flagged: {patterns[0].count}x same SQL shape")
    # => N+1 detector flagged: 3x same SQL shape
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire web_api_and_telemetry -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 42 statements in 35 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 2 statements omitted · full transcript in examples/__wire__/web_api_and_telemetry.sql

-- ── round trip 1 ──
INSERT INTO species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected

-- ── round trip 2 ──
CREATE TABLE IF NOT EXISTS room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
);

-- ── round trip 3 ──
INSERT INTO room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected

-- ── round trip 4 ──
CREATE TABLE IF NOT EXISTS loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);

-- ── round trip 5 ──
INSERT INTO loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected

-- ── round trip 6 ──
CREATE TABLE IF NOT EXISTS region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);

-- ── round trip 7 ──
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;

-- ── round trip 8 ──
CREATE TABLE IF NOT EXISTS dormitory (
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
    REFERENCES region (region_id) ON DELETE SET NULL
);

-- ── round trip 9 ──
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON dormitory (region_id)
  WHERE region_id IS NOT NULL;

-- ── round trip 10 ──
CREATE TABLE IF NOT EXISTS room (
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
    REFERENCES dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500),
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8)
);

-- ── round trip 11 ──
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;

-- ── round trip 12 ──
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON room (room_category_type_id);

-- ── round trip 13 ──
CREATE TABLE IF NOT EXISTS guest (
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
    REFERENCES species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);

-- ── round trip 14 ──
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON guest (last_name, guest_id);

-- ── round trip 15 ──
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON guest (species_type_id);

-- ── round trip 16 ──
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON guest (loyalty_tier_type_id);

-- ── round trip 17 ──
COMMIT;

-- ── round trip 18 ──
INSERT INTO guest (
  email,
  first_name,
  last_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
RETURNING
  guest_id,
  public_id,
  email,
  first_name,
  last_name,
  full_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in,
  created_at
/* op:api.create_guest */;
-- → 1 row

-- ── round trip 19 ──
UPDATE guest
SET phone = $1
WHERE guest_id = $2
RETURNING
  guest_id,
  public_id,
  email,
  first_name,
  last_name,
  full_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in,
  created_at
/* op:api.patch_guest */;
-- → 1 row

-- ── round trip 20 ──
SELECT
  guest_id,
  public_id,
  email,
  first_name,
  last_name,
  full_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in,
  created_at
FROM guest
ORDER BY guest_id ASC
/* op:api.list_guests_raw */;
-- → 1 row

-- ── round trip 21 ──
SELECT current_setting($1), current_setting($2);
-- → 1 row

-- ── round trip 22 · 4 statements pipelined ──
BEGIN READ ONLY;
SELECT $1;
-- → 1 row
SELECT $1;
-- → 1 row
COMMIT;

-- ── round trip 23 ──
SELECT $1;
-- → 1 row

-- ── round trip 24 ──
SELECT $1;
-- → 1 row

-- ── round trip 25 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT current_setting($1, $2);
-- → 1 row

-- ── round trip 26 ──
COMMIT;

-- ── round trip 27 ──
SELECT uuidv7();
-- → 1 row

-- ── round trip 28 ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1;
-- → 1 row

-- ── round trip 29 ──
SELECT extname, extversion
FROM pg_catalog.pg_extension
WHERE extname = ANY($1);
-- → 2 rows

-- ── round trip 30 · 3 statements pipelined ──
BEGIN;
CREATE TEMP TABLE IF NOT EXISTS pgdorm_doctor_stage (
  code TEXT NOT NULL,
  val BIGINT NOT NULL
) ON COMMIT DROP;
INSERT INTO pg_temp.pgdorm_doctor_stage (code, val)
SELECT u.c0, u.c1
FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord)
ORDER BY u.ord;
-- → 2 affected

-- ── round trip 31 ──
UPDATE pg_temp.pgdorm_doctor_stage
SET val = $1
WHERE code = $2
RETURNING OLD.val, NEW.val;
-- → 1 row

-- ── round trip 32 ──
SELECT has_database_privilege(current_database(), $1);
-- → 1 row

-- ── round trip 33 ──
SELECT
  guest_id,
  public_id,
  email,
  first_name,
  last_name,
  full_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in,
  created_at
FROM guest
WHERE email = $1;
-- → 1 row

-- … 2 more statements in examples/__wire__/web_api_and_telemetry.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Derived FastAPI request schemas automatically with `pg.Create[T]` and `pg.Patch[T]`
> - [x] Applied dirty-only updates safely with `pg.update(T).patch(body)`
> - [x] Encoded JSON bytes directly in Rust from PG binary rows with `pool.json()`
> - [x] Monitored query counts and open connections with `pool.stats()` and `.tag()`

> [!TIP]
> **🧪 Try it yourself**
>
> Send a second `PATCH` in `exercise_desk_api` with `json={"phone": None}` and inspect `dirty_fields` and the updated row. Notice `pg.Patch[Guest]` distinguishes an explicit `null` from an omitted key cleanly!

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/runtime/web/test_web.py`](../../tests/integration/runtime/web/test_web.py) · [`tests/integration/runtime/telemetry/test_telemetry.py`](../../tests/integration/runtime/telemetry/test_telemetry.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** Switch between client wire transcoding (`mode="wire"`) and PostgreSQL-side `json_agg` (`pool.json(q, mode="server")` via `JsonMode`), and plug in custom observability with `TelemetryHook` + `set_telemetry` — see the [Runtime & Pool Reference](../reference/runtime-and-pool.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"NOON RUSH! We need to add `rfid_tag` (unique) and `tusk_span_cm` (positive check constraint) to `dorm_badge` RIGHT NOW — while the lobby is full. Do NOT lock out check-ins!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Act V · Going Live](act5/index.md) | [Chapter 19 · Renovating While Open →](19_online_migrations.md) |
<!-- /dorm:nav -->
