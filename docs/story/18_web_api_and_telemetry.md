# Chapter 18 — The Booking Desk API

<!-- dorm:hero -->
**Path 5 · Chapter 18** · 🕛 Launch Day · 08:00 · ⏱ 11 min read · 🥜🥜◌◌◌

`pg.Create[T]` · `pg.Patch[T]` · `pool.json()` · `pool.stats()` · `.tag()`

▶ Run it yourself: [`examples/206_web_api_and_telemetry.py`](../../examples/206_web_api_and_telemetry.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=launch -->
> *Launch Day, 08:00. The lobby doors open in one hour, and the web frontend needs `POST /guests`, `PATCH /guests/{id}`, and `GET /guests-raw`.*
>
> **🐼 Panda (smug):** Easy! Copy-paste every `Guest` column into `GuestCreate`, `GuestPatch`, and `GuestResponse` Pydantic classes! Then fetch every row as a Python object, convert it to a dict, and serialize it to JSON!
>
> **👩‍💻 Maya (smug):** Why write three copies of the same table when `pg.Create[Guest]` and `pg.Patch[Guest]` derive themselves — and Ferris can encode `/guests-raw` from wire bytes straight to JSON in Rust?

## The mission

Glue code between an ORM and a web framework is where subtle drift hides: add a column to your table, forget to add it to `GuestPatch`, and the API silently ignores it. Maya wires FastAPI directly to `pgdorm` with zero boilerplate:

1. manage the pool cleanly through FastAPI's `lifespan` context manager and inject it via `Depends(get_pool)`,
2. map `pg.NoResultError` (`404`) and `pg.UniqueViolationError` (`409`) centrally with `@app.exception_handler`,
3. derive validated `POST` and `PATCH` Pydantic payloads straight from `Guest` using `pg.Create[Guest]` and `pg.Patch[Guest]` (including clearing nullable fields with explicit `null` and verifying `/openapi.json`),
4. encode read-heavy JSON endpoints directly from PG binary wire tuples in Rust via `pool.json()` with zero Python object hydration, and observe live query counts via `pool.stats()` and `.tag(...)`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Maintain parallel `GuestCreate`, `GuestUpdate`, and `GuestOut` models by hand, manually call `.model_dump(exclude_unset=True)`, and hydrate 5,000 `Guest` Python objects on `GET /guests` just to call `json.dumps(...)` on them one millisecond later.

## 1. FastAPI endpoints with `Create[T]`, `Patch[T]` and `pool.json()`

First, a tiny response shape for the `PATCH` route so we can inspect which fields were actually touched:

<!-- dorm:code web_api_and_telemetry#PatchGuestOut -->
```python title="examples/206_web_api_and_telemetry.py · PatchGuestOut"
class PatchGuestOut(BaseModel):
    full_name: str
    phone: str | None
    dirty_fields: list[str]
```
<!-- /dorm:code -->

Now build the three routes — notice `Guest` itself is both the database table **and** the FastAPI response model:

<!-- dorm:code web_api_and_telemetry#build_app -->
```python title="examples/206_web_api_and_telemetry.py · build_app"
def build_app(dsn: str | None = None, *, pool: pg.Pool | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        if pool is not None:
            app.state.pool = pool
            yield
            return
        assert dsn is not None
        managed = await pg.Pool.connect(dsn)
        app.state.pool = managed
        try:
            yield
        finally:
            await managed.close()

    app = FastAPI(title="The Elephant Dormitory Desk API", lifespan=lifespan)

    @app.exception_handler(pg.NoResultError)
    async def handle_not_found(_request: Request, exc: pg.NoResultError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(pg.UniqueViolationError)
    async def handle_conflict(_request: Request, exc: pg.UniqueViolationError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": f"conflict on {exc.constraint_name or 'unique constraint'}"},
        )

    @app.post("/guests")
    async def create_guest(body: pg.Create[Guest], db: PoolDep) -> Guest:
        return await db.one(pg.insert(Guest).values(body).returning(Guest).tag("api.create_guest"))

    @app.patch("/guests/{guest_id}")
    async def patch_guest(guest_id: int, body: pg.Patch[Guest], db: PoolDep) -> PatchGuestOut:
        updated = await db.one(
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
    async def list_guests_raw(db: PoolDep) -> Response:
        # Encodes PG binary wire rows straight to UTF-8 JSON bytes in Rust (zero Python hydration).
        payload = await db.json(
            pg.select(Guest).order_by(Guest.guest_id.asc()).tag("api.list_guests_raw")
        )
        return Response(content=payload, media_type="application/json")

    return app
```
<!-- /dorm:code -->

**What just happened**

- `lifespan` opens `pg.Pool.connect(dsn)` on startup and closes it cleanly on shutdown (accepting an injected `pool` in tests), while `PoolDep = Annotated[pg.Pool, Depends(get_pool)]` injects `request.app.state.pool` into every route without global singletons.
- `@app.exception_handler(pg.NoResultError)` and `@app.exception_handler(pg.UniqueViolationError)` translate database errors into `404` and `409` JSON responses once at the app boundary, keeping route handlers free of repetitive `try`/`except` blocks.
- `body: pg.Create[Guest]` generates a Pydantic-validated input schema automatically, **excluding** server-generated columns (`guest_id`, `public_id`, `full_name`, `created_at`) while enforcing required fields and types.
- `body: pg.Patch[Guest]` generates a partial-update schema that tracks `body.dirty_fields()` accurately. Passing it to `pg.update(Guest).patch(body)` emits SQL `SET` clauses **only** for the keys that actually arrived in the JSON request body (distinguishing omitted fields from explicit `null`!).
- `await db.json(pg.select(Guest)...)` executes the normal typed `SELECT`, reads PostgreSQL's binary wire rows inside Rust, and encodes them directly into ready-to-send UTF-8 JSON `bytes` for `Response(content=payload, media_type="application/json")` — skipping Python model hydration and Pydantic serialization altogether.

## 2. Exercise the API and inspect `pool.stats()`

Using `httpx.ASGITransport`, Maya exercises all three routes in-process and checks live pool telemetry:

<!-- dorm:code web_api_and_telemetry#exercise_desk_api -->
```python title="examples/206_web_api_and_telemetry.py · exercise_desk_api" hl_lines="24 30 39 47 53 59 74 79"
async def exercise_desk_api(pool: pg.Pool) -> None:
    app = build_app(pool=pool)
    transport = httpx.ASGITransport(app=app)
    before = pool.stats()

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://dorm") as client,
    ):
        # 1. POST Create[Guest] -> validates JSON, skips identity/generated cols, returns Guest.
        guest_payload = {
            "email": "Raja@Savanna.ORG",
            "first_name": "Raja",
            "last_name": "Ngorongoro",
            "species_type_id": int(Species.SAVANNA),
            "country": "TZ",
        }
        r_post = await client.post("/guests", json=guest_payload)
        created = r_post.json()
        print(
            f"POST /guests -> {r_post.status_code} {created['full_name']} "
            f"({created['email']}) badge={created['public_id']}"
        )
        # => POST /guests -> 200 Raja Ngorongoro (raja@savanna.org) badge=<UUIDv7>

        # 2. Duplicate email -> @app.exception_handler(pg.UniqueViolationError) returns 409.
        r_dup = await client.post("/guests", json=guest_payload)
        assert r_dup.status_code == 409
        print(f"POST /guests (dup) -> {r_dup.status_code}")
        # => POST /guests (dup) -> 409

        # 3. PATCH Patch[Guest] -> tracks exact dirty fields; omitted cols stay UNSET.
        r_patch = await client.patch(
            f"/guests/{created['guest_id']}",
            json={"phone": "+255 754 000 111"},
        )
        patched = r_patch.json()
        print(f"PATCH /guests -> dirty={patched['dirty_fields']} phone={patched['phone']}")
        # => PATCH /guests -> dirty=['phone'] phone=+255 754 000 111

        # 4. PATCH clearing a nullable field -> explicit null sets phone=None, omitted cols UNSET.
        r_clear = await client.patch(f"/guests/{created['guest_id']}", json={"phone": None})
        cleared = r_clear.json()
        assert cleared["dirty_fields"] == ["phone"]
        assert cleared["phone"] is None
        print(f"PATCH /guests (clear) -> dirty={cleared['dirty_fields']} phone={cleared['phone']}")
        # => PATCH /guests (clear) -> dirty=['phone'] phone=None

        # 5. Missing guest -> @app.exception_handler(pg.NoResultError) returns 404.
        r_miss = await client.patch("/guests/999999", json={"phone": "+255 000"})
        assert r_miss.status_code == 404
        print(f"PATCH /guests/999999 -> {r_miss.status_code}")
        # => PATCH /guests/999999 -> 404

        # 6. GET /guests-raw -> zero-hydration JSON bytes encoded in Rust from PG binary wire.
        r_raw = await client.get("/guests-raw")
        raw_rows = r_raw.json()
        print(f"GET /guests-raw -> {r_raw.status_code} ({len(raw_rows)} guest in wire JSON)")
        # => GET /guests-raw -> 200 (1 guest in wire JSON)

        # 7. GET /openapi.json -> verify generated OpenAPI schema from pg.Create[T] / pg.Patch[T].
        r_spec = await client.get("/openapi.json")
        assert r_spec.status_code == 200
        spec = r_spec.json()
        assert {"/guests", "/guests/{guest_id}", "/guests-raw"} <= set(spec["paths"])
        create_schema = spec["components"]["schemas"]["GuestCreate"]
        assert "email" in create_schema["properties"]
        assert "guest_id" not in create_schema["properties"]
        assert "full_name" not in create_schema["properties"]
        print(
            f"GET /openapi.json -> {r_spec.status_code} "
            f"({len(spec['paths'])} paths, GuestCreate excludes server cols)"
        )
        # => GET /openapi.json -> 200 (3 paths, GuestCreate excludes server cols)

    after = pool.stats()
    delta_q = after.queries_executed - before.queries_executed
    print(f"pool telemetry: +{delta_q} queries executed, open_conns={after.connections_open}")
    # => pool telemetry: +6 queries executed, open_conns=1
```
<!-- /dorm:code -->

**What just happened**

- `"Raja@Savanna.ORG"` passed straight through `LowerEmail` on insert and returned `raja@savanna.org` plus the PostgreSQL virtual `full_name` (`Raja Ngorongoro`) and `UUIDv7` badge; re-posting the same email triggered `@app.exception_handler(pg.UniqueViolationError)` and returned `409`.
- `PATCH /guests/{id}` with `{"phone": "+255 754 000 111"}` marked **only** `dirty=['phone']`, and a follow-up `PATCH` with `{"phone": None}` cleared `phone` back to `None` while still leaving every omitted column untouched. Patching a missing ID triggered `@app.exception_handler(pg.NoResultError)` for a clean `404`.
- `GET /guests-raw` returned valid UTF-8 JSON encoded in Rust directly from PostgreSQL's binary wire rows without constructing a single Python `Guest` object.
- `GET /openapi.json` confirmed FastAPI's generated OpenAPI contract exposes all three routes and that `GuestCreate` includes `email` while excluding server-generated columns (`guest_id`, `full_name`).
- `pool.stats()` confirmed `+6 queries executed, open_conns=1` — and every query carried its `/* op:api.* */` comment tag for `pg_stat_statements` and APM dashboards.

> [!TIP]
> **🦀 Ferris' basement: zero-hydration JSON vs typed models**
>
> Use `pool.all(...)` / `pool.one(...)` whenever your Python code needs to inspect fields, run business logic, or branch on types. Use `pool.json(...)` on read-only passthrough endpoints (like search listings or dashboards) where Python was only going to serialize the rows straight back to JSON anyway — skipping object allocation and Pydantic serialization slashes CPU time and memory pressure.

## 3. Launch pre-flight & N+1 diagnostics (`pg.doctor()` & `NPlusOnePattern`)

Before cutting over traffic, Maya wires two built-in production safeguards into her startup hook and CI smoke tests:

- **`await pg.doctor(pool, write_probe=True)`**: verifies genuine upstream PostgreSQL capabilities, wire protocol, and rolled-back `pg_temp`/`UNNEST`/`RETURNING OLD/NEW` probes in one structured `DoctorReport`.
- **`tr.n_plus_1_patterns(threshold=3)`**: groups repeated identical `ShapeHash` queries inside `pool.trace()` into structured `NPlusOnePattern` alerts so accidental N+1 loops fail CI before reaching production.

<!-- dorm:code web_api_and_telemetry#preflight_doctor_and_n_plus_one -->
```python title="examples/206_web_api_and_telemetry.py · preflight_doctor_and_n_plus_one" hl_lines="6 15"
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
<summary>🔭 What PostgreSQL received: 56 statements in 23 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 27 statements pipelined ──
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
CREATE INDEX IF NOT EXISTS ix_rgcvnxex
  ON desk.guest USING gin ((desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON desk.guest (loyalty_tier_type_id);
COMMIT;

-- ── round trip 2 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
/* op:api.create_guest */;
-- → 1 row

-- ── round trip 3 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
/* op:api.create_guest */;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23505

-- ── round trip 4 ──
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
/* op:api.patch_guest */;
-- → 1 row

-- ── round trip 5 ──
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
/* op:api.patch_guest */;
-- → 1 row

-- ── round trip 6 ──
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
/* op:api.patch_guest */;

-- ── round trip 7 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
ORDER BY guest_id ASC
/* op:api.list_guests_raw */;
-- → 1 row

-- ── round trip 8 ──
SELECT current_setting($1), current_setting($2);
-- → 1 row

-- ── round trip 9 · 4 statements pipelined ──
BEGIN READ ONLY;
SELECT $1;
-- → 1 row
SELECT $1;
-- → 1 row
COMMIT;

-- ── round trip 10 ──
SELECT $1;
-- → 1 row

-- ── round trip 11 ──
SELECT $1;
-- → 1 row

-- … 16 more statements in examples/__wire__/web_api_and_telemetry.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Managed the pool lifecycle with FastAPI `lifespan` and `Depends(get_pool)`
> - [x] Mapped `pg.NoResultError` → `404` and `pg.UniqueViolationError` → `409` via `@app.exception_handler`
> - [x] Derived FastAPI request & OpenAPI schemas automatically with `pg.Create[T]` and `pg.Patch[T]`
> - [x] Applied dirty-only updates (including explicit `null` clears) with `pg.update(T).patch(body)`
> - [x] Encoded JSON bytes directly in Rust from PG binary rows with `pool.json()`
> - [x] Monitored query counts and open connections with `pool.stats()` and `.tag()`

> [!TIP]
> **🧪 Try it yourself**
>
> Add a `GET /guests/{guest_id}` route that calls `await db.one(pg.select(Guest).where(Guest.guest_id == guest_id))` and hit it with an unknown ID — the `pg.NoResultError` handler automatically turns it into a `404` response without any extra boilerplate!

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
| [← Chapter 17 · ETL, Lakehouse & Reverse ETL](17_arrow_duckdb_lakehouse.md) | [Chapter 20 · Moby's Test Lab →](20_testing_your_app.md) |
<!-- /dorm:nav -->
