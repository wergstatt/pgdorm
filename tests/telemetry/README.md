# Structured Telemetry, PoolStats & OpenTelemetry Spans

Zero-cost-when-off observability built directly into the Rust wire layer: lock-free `PoolStats` counters (RTTs, prepared cache hit ratio, errors, connection counts), `TelemetryHook` protocol, stdlib `LoggingTelemetry` (slow-query & SQLSTATE error alerts), and duck-typed `OtelTelemetry` emitting PostgreSQL semantic-convention spans tagged with `/* op:... */`.

> Source: [schema.py](./schema.py) · [test_telemetry.py](./test_telemetry.py)

## Schema

![Schema ERD](./schema.svg)

## Verified Queries & PostgreSQL 18 Plans

### `otel_select`

- **Round-trips:** 1 RTT
- **PG 18 Plan (`enable_seqscan = off`):** `Index Scan using service_event_code_key`

```sql
SELECT "service_event_id", "code", "latency_ms"
FROM "service_event"
WHERE "code" = $1
/* op:telemetry.otel_select */
```
