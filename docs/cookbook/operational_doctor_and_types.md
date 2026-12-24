# Production Readiness: Doctor, Custom Types & Errors

**Problem:** Before promoting a service to production, you need to verify that the live PostgreSQL cluster supports pipelining, prepared statements, transaction-local RLS GUCs, and `pg_temp` staging; bind custom application and PostgreSQL wire types cleanly; freeze the schema registry against accidental late mutation; and handle database and query errors through typed exception contracts.

---

## Architecture at a glance

- **`pgd.doctor(pool, write_probe=True)`** returns a typed **`DoctorReport`** of **`DoctorCheck`** probes covering server version, TLS, 1-RTT pipelining, prepared statement caching, RLS `set_config`, `uuidv7()`, `pg_catalog` access, and `pg_temp` staging.
- **`pgd.TypeDecorator`** normalizes values at the Python/wire boundary (`UpperBadgeCode`), while **`pgd.CustomType`** binds native or extension PostgreSQL types (`macaddr`) without boilerplate.
- **`pgd.Registry.freeze()`** validates and locks the schema set against late subtype mutation.
- **Typed error hierarchy** distinguishes `NotNullViolationError` (a subclass of `IntegrityError`), `MultipleResultsError`, `QueryBuildError`, and `SchemaLintError`.

---

## 1. Run live PostgreSQL readiness probes with `pgd.doctor`

<!-- dorm:code cookbook_operational_doctor_and_types#run_production_doctor -->
```python title="examples/cookbook_operational_doctor_and_types.py · run_production_doctor" hl_lines="8"
async def run_production_doctor(pool: pgd.Pool) -> None:
    # Execute pg.doctor with write_probe=True to verify PG 18 wire, RLS, and staging readiness.
    report: DoctorReport = await pgd.doctor(pool, write_probe=True)
    assert isinstance(report, DoctorReport)
    assert all(isinstance(chk, DoctorCheck) for chk in report.checks)
    failed = [c.name for c in report.checks if c.status is pgd.enums.CheckStatus.FAIL]
    print(f"doctor ok={report.ok} checks={len(report.checks)} failed={failed}")
    # => doctor ok=True checks=14 failed=[]
```
<!-- /dorm:code -->

---

## 2. Freeze the schema `Registry` and persist `TypeDecorator` & `CustomType`

<!-- dorm:code cookbook_operational_doctor_and_types#verify_custom_types_and_registry -->
```python title="examples/cookbook_operational_doctor_and_types.py · verify_custom_types_and_registry" hl_lines="7 22"
async def verify_custom_types_and_registry(pool: pgd.Pool, dorm: Dormitory) -> None:
    # Freeze the operational table set in pg.Registry so late schema mutations fail fast.
    registry = pgd.Registry(*ACT1_TABLES, DoorGateway)
    frozen = registry.freeze()
    assert frozen.get("door_gateway", schema="ops") is DoorGateway
    print(f"frozen registry tables={len(frozen.tables)}")
    # => frozen registry tables=8

    # Persist and hydrate a DoorGateway using TypeDecorator and CustomType(macaddr).
    gw = await pool.one(
        pgd.insert(DoorGateway)
        .values(
            DoorGateway(
                dormitory_id=dorm.dormitory_id,
                badge_code="  lis-gate-01 ",
                mac_address="08:00:2b:01:02:03",
            )
        )
        .returning(DoorGateway)
    )
    print(f"gateway hydrated: code={gw.badge_code!r} mac={gw.mac_address!r}")
    # => gateway hydrated: code='LIS-GATE-01' mac='08:00:2b:01:02:03'
```
<!-- /dorm:code -->

---

## 3. Handle typed database, cardinality, query, and schema errors

<!-- dorm:code cookbook_operational_doctor_and_types#demonstrate_typed_error_contracts -->
```python title="examples/cookbook_operational_doctor_and_types.py · demonstrate_typed_error_contracts" hl_lines="16 23 30 38"
async def demonstrate_typed_error_contracts(pool: pgd.Pool, dorm: Dormitory) -> None:
    # 1. NotNullViolationError (subclass of IntegrityError) on NULL required column.
    try:
        await pool.execute(
            pgd.insert(DoorGateway).values(
                DoorGateway(
                    dormitory_id=dorm.dormitory_id,
                    badge_code="LIS-GATE-02",
                    mac_address=cast(MacAddr, None),
                )
            )
        )
    except pgd.NotNullViolationError as exc:
        assert isinstance(exc, pgd.IntegrityError)
        print(f"not-null caught: {type(exc).__name__} ({exc.sqlstate})")
        # => not-null caught: NotNullViolationError (23502)

    # 2. MultipleResultsError when .one() receives more than one row.
    try:
        await pool.one(pgd.select(Room).order_by(Room.room_id.asc()))
    except pgd.MultipleResultsError:
        print("cardinality caught: MultipleResultsError")
        # => cardinality caught: MultipleResultsError

    # 3. QueryBuildError when an invalid query shape is constructed before touching the wire.
    try:
        pgd.grouping_sets()
    except pgd.QueryBuildError:
        print("query build caught: QueryBuildError")
        # => query build caught: QueryBuildError

    # 4. SchemaLintError when registering an invalid class.
    try:
        pgd.Registry(Guest).freeze()
        pgd.Registry(pgd.Table)
    except pgd.SchemaLintError:
        print("schema lint caught: SchemaLintError")
        # => schema lint caught: SchemaLintError

    # 5. Compile INET/CIDR/Interval/LIKE escaping and verify PgInfinity & typed error hierarchy.
    assert issubclass(pgd.DatumVersionMismatchError, pgd.PostgresError)
    assert issubclass(pgd.InFailedSqlTransactionError, pgd.PostgresError)
    assert issubclass(pgd.OnCommitError, (pgd.PgdormError, ExceptionGroup))
    assert issubclass(pgd.OutcomeUnknownError, pgd.PgdormError)
    assert issubclass(pgd.WireTimeoutError, pgd.PgdormError)
    assert pgd.Interval(months=1, days=15).months == 1
    assert pgd.escape_like("100%_vip") == r"100\%\_vip"
    assert date(2026, 1, 1) < pgd.enums.PgInfinity.POSITIVE
    subnet_q = pgd.select(GatewaySubnet).where(
        GatewaySubnet.host_ip.inet_contained_by(IPv4Network("10.0.0.0/8"))
        & GatewaySubnet.active_window.overlaps(pgd.Range(lower=date(2026, 1, 1), upper=None))
    )
    assert "<<" in pgd.compile(subnet_q).sql
```
<!-- /dorm:code -->

**Key takeaways**

- Running `pgd.doctor(pool, write_probe=True)` during startup or deploy smoke tests catches pooler misconfigurations (e.g., disabled prepared statements or missing `CREATE` privileges) before traffic arrives.
- Catching specific subclasses (`NotNullViolationError`, `MultipleResultsError`, `QueryBuildError`, `SchemaLintError`) keeps error handling explicit without string-matching SQLSTATE codes.

---

## Live wire transcript

> [!NOTE]
> Round trips 9–10 below (`ops.room_availability`) come from the script's `cache_room_availability()` helper (`examples/cookbook_operational_doctor_and_types.py:84`), which exercises cached/unlogged room-availability reads and writes alongside the three steps above.

<!-- dorm:wire cookbook_operational_doctor_and_types -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 26 statements in 12 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 4 statements pipelined ──
SELECT current_setting($1), current_setting($2), current_setting($3), current_setting($4);
-- → 1 row
SELECT uuidv7();
-- → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1;
-- → 1 row
SELECT extname, extversion
FROM pg_catalog.pg_extension
WHERE extname = ANY($1);
-- → 2 rows

-- ── round trip 2 · 4 statements pipelined ──
BEGIN READ ONLY;
SELECT $1;
-- → 1 row
SELECT $1;
-- → 1 row
COMMIT;

-- ── round trip 3 ──
SELECT $1;
-- → 1 row

-- ── round trip 4 ──
SELECT $1;
-- → 1 row

-- ── round trip 5 · 4 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT current_setting($1, $2);
-- → 1 row
COMMIT;

-- ── round trip 6 · 6 statements pipelined ──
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
UPDATE pg_temp.pgdorm_doctor_stage
SET val = $1
WHERE code = $2
RETURNING OLD.val, NEW.val;
-- → 1 row
UPDATE pg_temp.pgdorm_doctor_stage
SET val = $1
WHERE code = $2
RETURNING OLD.val, NEW.val;
SELECT has_database_privilege(current_database(), $1);
-- → 1 row

-- ── round trip 7 ──
ROLLBACK;

-- ── round trip 8 ──
INSERT INTO ops.door_gateway (dormitory_id, badge_code, mac_address)
VALUES ($1, $2, $3)
RETURNING door_gateway_id, dormitory_id, badge_code, mac_address;
-- → 1 row

-- ── round trip 9 ──
INSERT INTO ops.room_availability (room_id, available_on, is_available)
VALUES ($1, $2, $3)
RETURNING room_availability_id, room_id, available_on, is_available;
-- → 1 row

-- ── round trip 10 ──
SELECT room_availability_id, room_id, available_on, is_available
FROM ops.room_availability
WHERE room_availability_id = $1;
-- → 1 row

-- ── round trip 11 ──
INSERT INTO ops.door_gateway (dormitory_id, badge_code, mac_address)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23502

-- ── round trip 12 ──
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
ORDER BY room_id ASC;
-- → 12 rows
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Optimistic Concurrency & Algebra](optimistic_concurrency_and_algebra.md) | [Probing Complex & Migration SQL →](probing_complex_and_migration_sql.md) |
<!-- /dorm:nav -->
