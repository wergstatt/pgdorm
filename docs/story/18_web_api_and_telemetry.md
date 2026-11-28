# Act V · Chapter 18 — FastAPI Booking Desk & Pool Telemetry

The Elephant Dormitory is ready to open its public REST API. Rather than hand-maintaining duplicate Pydantic `GuestCreate` and `GuestUpdate` schemas that slowly drift from the database tables, Maya derives them automatically from `Guest` using **`pg.Create[Guest]`** and **`pg.Patch[Guest]`**.

## Zero-Boilerplate DTOs & Wire-Speed `pool.json()`

- **`pg.Create[Guest]`** automatically excludes identity PKs, virtual generated columns (`full_name`), and `server_managed` timestamps (`created_at`), while validating types and enums cleanly in FastAPI.
- **`pg.Patch[Guest]`** tracks exact dirty fields (`body.dirty_fields()` / `body.dirty_mask`), leaving omitted fields as `pg.UNSET` so `pg.update(Guest).patch(body)` never accidentally overwrites untouched columns with `NULL`.
- **`await pool.json(...)`** tells PostgreSQL 18 to serialize the result set to JSON on the database server and hands FastAPI raw `bytes` — skipping Python model hydration and re-serialization altogether!

{{code: web_api_and_telemetry#build_app}}

## Live ASGI Round-Trip & Pool Telemetry

Every query carries an `.tag("api.create_guest")` comment that survives into `pg_stat_statements`, while `pool.stats()` exposes live query counts, prepared-statement hit ratios, and open connection counts (pair with `pg.LoggingTelemetry` or `pg.OtelTelemetry` in production):

{{code: web_api_and_telemetry#exercise_desk_api}}

!!! note "Deep Dive"
    See `tests/web/README.md` and `tests/telemetry/README.md` for `json_one()`, `after_connect`, per-statement timeouts, and OpenTelemetry span adapters.
