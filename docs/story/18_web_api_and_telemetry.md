# Chapter 18 — The Booking Desk API

<!-- dorm:hero -->
**Act IV · Chapter 18** · 🕛 Launch Day · 08:00 · ⏱ 11 min read · 🥜🥜◌◌◌

`pgd.Create[T]` · `pgd.Patch[T]` · `pool.json()` · `pool.stats()` · `.tag()`

▶ Run it yourself: [`examples/web_api_and_telemetry.py`](../../examples/web_api_and_telemetry.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=launch -->
> *Launch Day, 08:00. The lobby doors open in one hour, and the web frontend needs `POST /guests`, `PATCH /guests/{id}`, and `GET /guests-raw`.*
>
> **🦒 Gerald (smug):** Easy! Copy-paste every `Guest` column into `GuestCreate`, `GuestPatch`, and `GuestResponse` Pydantic classes! Then fetch every row as a Python object, convert it to a dict, and serialize it to JSON!
>
> **👩‍💻 Maya (smug):** Why write three copies of the same table when `pgd.Create[Guest]` and `pgd.Patch[Guest]` derive themselves — and Otis can aggregate `/guests-raw` directly into UTF-8 JSON bytes inside PostgreSQL in 1 RTT?

## The mission

Glue code between an ORM and a web framework is where subtle drift hides: add a column to your table, forget to add it to `GuestPatch`, and the API silently ignores it. Maya wires FastAPI directly to `pgdorm` with zero boilerplate:

1. manage the pool cleanly through FastAPI's `lifespan` context manager and inject it via `Depends(get_pool)`,
2. map `pgd.errors.NoResultError` (`404`) and `pgd.errors.UniqueViolationError` (`409`) centrally with `@app.exception_handler`,
3. derive validated `POST` and `PATCH` Pydantic payloads straight from `Guest` using `pgd.Create[Guest]` and `pgd.Patch[Guest]` (including clearing nullable fields with explicit `null` and verifying `/openapi.json`),
4. return read-heavy JSON endpoints directly from PostgreSQL via `pool.json()` (`JsonMode.SERVER` default, with decorrelated CTE JSON aggregation and zero Python object hydration), and observe live query counts via `pool.stats()` and `.tag(...)`.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Maintain parallel `GuestCreate`, `GuestUpdate`, and `GuestOut` models by hand, manually call `.model_dump(exclude_unset=True)`, and hydrate 5,000 `Guest` Python objects on `GET /guests` just to call `json.dumps(...)` on them one millisecond later.

## 1. FastAPI endpoints with `Create[T]`, `Patch[T]` and `pool.json()`

First, a tiny response shape for the `PATCH` route so we can inspect which fields were actually touched:

<!-- dorm:code web_api_and_telemetry#PatchGuestOut -->
```python title="examples/web_api_and_telemetry.py · PatchGuestOut"
class PatchGuestOut(BaseModel):
    full_name: str
    phone: str | None
    dirty_fields: list[str]
```
<!-- /dorm:code -->

Now build the four routes — notice `Guest` itself is both the database table **and** the FastAPI response model:

<!-- dorm:code web_api_and_telemetry#build_app -->
```python title="examples/web_api_and_telemetry.py · build_app"
def build_app(dsn: str | None = None, *, pool: pgd.Pool | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        if pool is not None:
            app.state.pool = pool
            yield
            return
        assert dsn is not None
        managed = await pgd.Pool.connect(
            dsn, config=pgd.PoolConfig(application_name="dorm-desk-api")
        )
        app.state.pool = managed
        try:
            yield
        finally:
            await managed.close()

    app = FastAPI(title="The Elephant Dormitory Desk API", lifespan=lifespan)

    @app.exception_handler(pgd.errors.NoResultError)
    async def handle_not_found(_request: Request, exc: pgd.errors.NoResultError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(pgd.errors.UniqueViolationError)
    async def handle_conflict(
        _request: Request, exc: pgd.errors.UniqueViolationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": f"conflict on {exc.constraint_name or 'unique constraint'}"},
        )

    @app.post("/guests")
    async def create_guest(body: pgd.Create[Guest], db: PoolDep) -> Guest:
        return await db.insert(body, tag="api.create_guest")

    @app.get("/guests/by-badge/{public_id}")
    async def get_guest_by_badge(public_id: UUID, db: PoolDep) -> Guest:
        guest = await db.get(Guest.public_id, public_id)
        if guest is None:
            raise pgd.errors.NoResultError(f"Guest badge {public_id} not found")
        return guest

    @app.patch("/guests/{guest_id}")
    async def patch_guest(guest_id: int, body: pgd.Patch[Guest], db: PoolDep) -> PatchGuestOut:
        updated = await db.update(guest_id, body, tag="api.patch_guest")
        return PatchGuestOut(
            full_name=updated.full_name,
            phone=updated.phone,
            dirty_fields=list(body.dirty_fields()),
        )

    @app.get("/guests-raw")
    async def list_guests_raw(db: PoolDep) -> Response:
        # Aggregates UTF-8 JSON bytes directly in PostgreSQL (JsonMode.SERVER default).
        payload = await db.json(
            pgd.select(Guest).order_by(Guest.guest_id.asc()).tag("api.list_guests_raw")
        )
        return Response(content=payload, media_type="application/json")

    return app
```
<!-- /dorm:code -->

**What just happened**

- `lifespan` opens `pgd.Pool.connect(dsn)` on startup and closes it cleanly on shutdown (accepting an injected `pool` in tests), while `PoolDep = Annotated[pgd.Pool, Depends(get_pool)]` injects `request.app.state.pool` into every route without global singletons.
- `@app.exception_handler(pgd.errors.NoResultError)` and `@app.exception_handler(pgd.errors.UniqueViolationError)` translate database errors into `404` and `409` JSON responses once at the app boundary, keeping route handlers free of repetitive `try`/`except` blocks.
- `body: pgd.Create[Guest]` generates a Pydantic-validated input schema automatically, **excluding** server-generated columns (`guest_id`, `public_id`, `full_name`, `created_at`) while enforcing required fields and types.
- `body: pgd.Patch[Guest]` generates a partial-update schema that tracks `body.dirty_fields()` accurately. Passing it to `await db.update(guest_id, body, tag=...)` emits SQL `SET` clauses **only** for the keys that actually arrived in the JSON request body (distinguishing omitted fields from explicit `null`!).
- `await db.json(pgd.select(Guest)...)` defaults to `JsonMode.SERVER`, compiling the typed `SELECT` into a decorrelated CTE JSON aggregation directly inside PostgreSQL and returning ready-to-send UTF-8 JSON `bytes` for `Response(content=payload, media_type="application/json")` — skipping Python model hydration and Pydantic serialization altogether. Pass `mode=pgd.enums.JsonMode.CLIENT` to opt into client-side encoding.

## 2. Exercise the API and inspect `pool.stats()`

Using `httpx.ASGITransport`, Maya exercises all four routes in-process and checks live pool telemetry:

<!-- dorm:code web_api_and_telemetry#exercise_desk_api -->
```python title="examples/web_api_and_telemetry.py · exercise_desk_api" hl_lines="24 30 39 47 53 60 66 86 91"
async def exercise_desk_api(pool: pgd.Pool) -> None:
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

        # 2. Duplicate email -> @app.exception_handler(pgd.errors.UniqueViolationError) returns 409.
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

        # 5. Missing guest -> @app.exception_handler(pgd.errors.NoResultError) returns 404.
        r_miss = await client.patch("/guests/999999", json={"phone": "+255 000"})
        assert r_miss.status_code == 404
        print(f"PATCH /guests/999999 -> {r_miss.status_code}")
        # => PATCH /guests/999999 -> 404

        # 6. GET /guests/by-badge/{public_id} -> typed unique-column lookup via db.get().
        r_badge = await client.get(f"/guests/by-badge/{created['public_id']}")
        assert r_badge.status_code == 200
        assert r_badge.json()["email"] == "raja@savanna.org"
        print(f"GET /guests/by-badge -> {r_badge.status_code} {r_badge.json()['full_name']}")
        # => GET /guests/by-badge -> 200 Raja Ngorongoro

        # 7. GET /guests-raw -> zero-hydration JSON bytes aggregated directly in PostgreSQL.
        r_raw = await client.get("/guests-raw")
        raw_rows = r_raw.json()
        print(f"GET /guests-raw -> {r_raw.status_code} ({len(raw_rows)} guest in wire JSON)")
        # => GET /guests-raw -> 200 (1 guest in wire JSON)

        # 8. GET /openapi.json -> verify OpenAPI schema from pgd.Create[T] / pgd.Patch[T].
        r_spec = await client.get("/openapi.json")
        assert r_spec.status_code == 200
        spec = r_spec.json()
        assert {
            "/guests",
            "/guests/by-badge/{public_id}",
            "/guests/{guest_id}",
            "/guests-raw",
        } <= set(spec["paths"])
        create_schema = spec["components"]["schemas"]["GuestCreate"]
        assert "email" in create_schema["properties"]
        assert "guest_id" not in create_schema["properties"]
        assert "full_name" not in create_schema["properties"]
        print(
            f"GET /openapi.json -> {r_spec.status_code} "
            f"({len(spec['paths'])} paths, GuestCreate excludes server cols)"
        )
        # => GET /openapi.json -> 200 (4 paths, GuestCreate excludes server cols)

    after = pool.stats()
    delta_q = after.queries_executed - before.queries_executed
    print(f"pool telemetry: +{delta_q} queries executed, open_conns={after.connections_open}")
    # => pool telemetry: +7 queries executed, open_conns=1
```
<!-- /dorm:code -->

**What just happened**

- `"Raja@Savanna.ORG"` passed straight through `LowerEmail` on insert and returned `raja@savanna.org` plus the PostgreSQL virtual `full_name` (`Raja Ngorongoro`) and `UUIDv7` badge; re-posting the same email triggered `@app.exception_handler(pgd.errors.UniqueViolationError)` and returned `409`.
- `PATCH /guests/{id}` with `{"phone": "+255 754 000 111"}` marked **only** `dirty=['phone']`, and a follow-up `PATCH` with `{"phone": None}` cleared `phone` back to `None` while still leaving every omitted column untouched. Patching a missing ID triggered `@app.exception_handler(pgd.errors.NoResultError)` for a clean `404`.
- `GET /guests-raw` returned valid UTF-8 JSON aggregated directly by PostgreSQL without constructing a single Python `Guest` object.
- `GET /openapi.json` confirmed FastAPI's generated OpenAPI contract exposes all four routes and that `GuestCreate` includes `email` while excluding server-generated columns (`guest_id`, `full_name`).
- `pool.stats()` confirmed `+7 queries executed, open_conns=1` — and every query carried its `/* op:api.* */` comment tag for `pg_stat_statements` and APM dashboards.

> [!TIP]
> **🦛 Otis's basement: zero-hydration JSON vs typed models**
>
> Use `pool.all(...)` / `pool.one(...)` whenever your Python code needs to inspect fields, run business logic, or branch on types. Use `pool.json(...)` on read-only passthrough endpoints (like search listings or dashboards) where Python was only going to serialize the rows straight back to JSON anyway — skipping object allocation and Pydantic serialization slashes CPU time and memory pressure.

## 3. Launch pre-flight & N+1 diagnostics (`pgd.doctor()` & `NPlusOnePattern`)

Before cutting over traffic, Maya wires two built-in production safeguards into her startup hook and CI smoke tests:

- **`await pgd.doctor(pool, write_probe=True)`**: verifies genuine upstream PostgreSQL capabilities, wire protocol, and rolled-back `pg_temp`/`UNNEST`/`RETURNING OLD/NEW` probes in one structured `DoctorReport`.
- **`tr.n_plus_1_patterns(threshold=3)`**: groups repeated identical `ShapeHash` queries inside `pool.trace()` into structured `NPlusOnePattern` alerts so accidental N+1 loops fail CI before reaching production.

<!-- dorm:code web_api_and_telemetry#preflight_doctor_and_n_plus_one -->
```python title="examples/web_api_and_telemetry.py · preflight_doctor_and_n_plus_one" hl_lines="6 15"
async def preflight_doctor_and_n_plus_one(pool: pgd.Pool) -> None:
    # 1. Pre-flight check: verify PG engine baseline, protocol, and rolled-back write probes.
    report = await pgd.doctor(pool, write_probe=True)
    assert report.ok
    print(f"doctor pre-flight: ok={report.ok} ({len(report.checks)} checks passed)")
    # => doctor pre-flight: ok=True (8 checks passed)

    # 2. Catch an accidental N+1 query loop before launch with trace().n_plus_1_patterns().
    async with pool.trace() as tr:
        for _ in range(3):
            await pool.all(pgd.select(Guest).where(Guest.email == "raja@savanna.org"))
    patterns = tr.n_plus_1_patterns(threshold=3)
    assert len(patterns) == 1
    print(f"N+1 detector flagged: {patterns[0].count}x same SQL shape")
    # => N+1 detector flagged: 3x same SQL shape
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire web_api_and_telemetry -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 13 statements in 12 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.create_guest */;
-- → 1 row

-- ── round trip 2 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.create_guest */;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23505

-- ── round trip 3 ──
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */;
-- → 1 row

-- ── round trip 4 ──
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */;
-- → 1 row

-- ── round trip 5 ──
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
/* op:api.patch_guest */;

-- ── round trip 6 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE public_id = $1;
-- → 1 row

-- ── round trip 7 ──
SELECT coalesce(json_agg(json_build_object('guest_id', _pgdorm_j.guest_id, 'public_id', _pgdorm_j.public_id, 'email', _pgdorm_j.email, 'first_name', _pgdorm_j.first_name, 'last_name', _pgdorm_j.last_name, 'full_name', _pgdorm_j.full_name, 'species_type_id', _pgdorm_j.species_type_id, 'phone', _pgdorm_j.phone, 'country', _pgdorm_j.country, 'birth_date', _pgdorm_j.birth_date, 'loyalty_tier_type_id', _pgdorm_j.loyalty_tier_type_id, 'peanut_points', _pgdorm_j.peanut_points, 'reinforced_floor', _pgdorm_j.reinforced_floor, 'extra_peanuts', _pgdorm_j.extra_peanuts, 'mud_bath_access', _pgdorm_j.mud_bath_access, 'pillow', _pgdorm_j.pillow, 'marketing_opt_in', _pgdorm_j.marketing_opt_in, 'created_at', CASE WHEN _pgdorm_j.created_at IS NULL THEN NULL WHEN NOT isfinite(_pgdorm_j.created_at) THEN (_pgdorm_j.created_at)::text WHEN date_trunc('second', _pgdorm_j.created_at) = _pgdorm_j.created_at THEN to_char(_pgdorm_j.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') ELSE to_char(_pgdorm_j.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END)), '[]'::json)
FROM (
  SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
  FROM desk.guest
  ORDER BY guest_id ASC
) AS _pgdorm_j
/* op:api.list_guests_raw */;
-- → 1 row

-- ── round trip 8 · 2 statements pipelined ──
SELECT $1;
-- → 1 row
SELECT $1;
-- → 1 row

-- ── round trip 9 ──
SELECT has_schema_privilege(CURRENT_SCHEMA, $1);
-- → 1 row

-- ── round trip 10 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row

-- ── round trip 11 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row

-- ── round trip 12 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Managed the pool lifecycle with FastAPI `lifespan` and `Depends(get_pool)`
> - [x] Mapped `pgd.errors.NoResultError` → `404` and `pgd.errors.UniqueViolationError` → `409` via `@app.exception_handler`
> - [x] Derived FastAPI request & OpenAPI schemas automatically with `pgd.Create[T]` and `pgd.Patch[T]`
> - [x] Applied dirty-only updates (including explicit `null` clears) with `db.update(guest_id, body)`
> - [x] Aggregated JSON bytes directly in PostgreSQL in 1 RTT with `pool.json()`
> - [x] Monitored query counts and open connections with `pool.stats()` and `.tag()`

> [!TIP]
> **🧪 Try it yourself**
>
> Add a `GET /guests/{guest_id}` route that calls `await db.one(pgd.select(Guest).where(Guest.guest_id == guest_id))` and hit it with an unknown ID — the `pgd.errors.NoResultError` handler automatically turns it into a `404` response without any extra boilerplate!

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/runtime/web/test_web.py`](../../tests/integration/runtime/web/test_web.py) · [`tests/integration/runtime/telemetry/test_telemetry.py`](../../tests/integration/runtime/telemetry/test_telemetry.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** `pool.json()` defaults to PostgreSQL-side decorrelated CTE aggregation (`pgd.enums.JsonMode.SERVER`) and supports explicit client-side encoding (`pool.json(q, mode=pgd.enums.JsonMode.CLIENT)`), and you can plug in custom observability with `TelemetryHook` + `set_telemetry` — see the [Runtime & Pool Reference](../reference/runtime-and-pool.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"NOON RUSH! We need to add `rfid_tag` (unique) and `tusk_span_cm` (positive check constraint) to `dorm_badge` RIGHT NOW — while the lobby is full. Do NOT lock out check-ins!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Act IV · Web APIs, Telemetry & Online Evolution](act4/index.md) | [Chapter 19 · Renovating While Open →](19_online_migrations.md) |
<!-- /dorm:nav -->
