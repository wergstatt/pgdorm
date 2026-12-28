# Act IV — Web APIs, Telemetry & Online Evolution

<!-- dorm:comic scene=launch -->
> *Launch Day. The FastAPI booking desk is taking live traffic, operations wants per-query wire telemetry, and Management wants a zero-downtime schema rollout before lunch.*
>
> **👩‍💻 Maya (happy):** Typed `Create[T]` and `Patch[T]` endpoints, 1-RTT server JSON aggregation, pool metrics, and lock-safe `CONCURRENTLY` migrations while the lobby stays open. Let's ship it!

**Launch Day.** The Dormitory is ready for live production traffic. In Act IV you'll expose FastAPI endpoints derived straight from your tables with 1-RTT `pool.json()` and structured telemetry, and roll out online schema changes without blocking live traffic.

## This act's shifts

<!-- dorm:chapters 4 -->
| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 18 | [The Booking Desk API](../18_web_api_and_telemetry.md) | FastAPI request models derived from your tables, and JSON aggregated directly by PostgreSQL in 1 RTT. | `pgd.Create[T]` `pgd.Patch[T]` `pool.json()` |
| 19 | [Renovating While Open](../19_online_migrations.md) | Schema changes planned into lock-friendly steps, applied while the lobby stays open. | `plan_migration()` `sync_schema()` `check_drift()` |
<!-- /dorm:chapters -->

## The complete Launch Day schema

By Launch Day all four Dormitory sub-schemas (`core`, `desk`, `ops`, `security`) work together cleanly — see the [Dormitory Schema (Full Example)](../../reference/dormitory-schema.md) for per-schema diagrams and every table definition, or inspect the stitched overview below:

<!-- dorm:erd full -->
<!-- /dorm:erd -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 15 · A Million Door Scans](../15_partitioning_door_events.md) | [Chapter 18 · The Booking Desk API →](../18_web_api_and_telemetry.md) |
<!-- /dorm:nav -->
