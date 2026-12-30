# Cookbook: Production readiness checks with pgd.doctor, custom types, Registry, and typed errors.

import asyncio
from datetime import date
from ipaddress import IPv4Network
from typing import Annotated, cast

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from pgdorm.typing import DoctorCheck, DoctorReport
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, Room, RoomAvailability

SCHEMA = "ex_cookbook_operational_doctor_and_types"


class UpperBadgeCode(pgd.types.TypeDecorator[str, str]):
    """Normalize hardware gateway badge codes to uppercase on bind and read."""

    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().upper()

    def process_result_value(self, value: str) -> str:
        return value.upper()


type BadgeCode = Annotated[str, UpperBadgeCode()]
type MacAddr = Annotated[str, pgd.types.CustomType(pg_type="macaddr")]


class DoorGateway(pgd.Table, schema="ops"):
    door_gateway_id: pgd.Col[int] = pgd.pk()
    dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    badge_code: pgd.Col[BadgeCode] = pgd.col(unique=True)
    mac_address: pgd.Col[MacAddr]


class GatewaySubnet(pgd.Table, schema="ops"):
    gateway_subnet_id: pgd.Col[int] = pgd.pk()
    host_ip: pgd.Col[pgd.types.Inet]
    subnet: pgd.Col[pgd.types.Cidr]
    active_window: pgd.Col[pgd.types.Range[date]]
    wal_lsn: pgd.Col[pgd.types.PgLsn]
    last_xid: pgd.Col[pgd.types.Xid8]
    rel_oid: pgd.Col[pgd.types.Oid8]
    ctid_ref: pgd.Col[pgd.types.Tid]


async def run_production_doctor(pool: pgd.Pool) -> None:
    # Execute pgd.doctor with write_probe=True to verify PG 18 wire, RLS, and staging readiness.
    report: DoctorReport = await pgd.doctor(pool, write_probe=True)
    assert isinstance(report, DoctorReport)
    assert all(isinstance(chk, DoctorCheck) for chk in report.checks)
    failed = [c.name for c in report.checks if c.status is pgd.enums.CheckStatus.FAIL]
    print(f"doctor ok={report.ok} checks={len(report.checks)} failed={failed}")
    # => doctor ok=True checks=8 failed=[]


async def verify_custom_types_and_registry(pool: pgd.Pool, dorm: Dormitory) -> None:
    # Freeze the operational table set in pgd.Registry so late schema mutations fail fast.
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


async def cache_room_availability(pool: pgd.Pool, rooms: list[Room]) -> None:
    # Store and query an unlogged RoomAvailability cache entry without WAL overhead.
    assert RoomAvailability.__pg_unlogged__ is True
    slot = await pool.one(
        pgd.insert(RoomAvailability)
        .values(RoomAvailability(room_id=rooms[0].room_id, available_on=date(2026, 7, 1)))
        .returning(RoomAvailability)
    )
    cached = await pool.one(
        pgd.select(RoomAvailability).where(
            RoomAvailability.room_availability_id == slot.room_availability_id
        )
    )
    print(
        f"unlogged cache: room={rooms[0].number} on={cached.available_on} "
        f"available={cached.is_available}"
    )
    # => unlogged cache: room=101 on=2026-07-01 available=True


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
    except pgd.errors.NotNullViolationError as exc:
        assert isinstance(exc, pgd.errors.IntegrityError)
        print(f"not-null caught: {type(exc).__name__} ({exc.sqlstate})")
        # => not-null caught: NotNullViolationError (23502)

    # 2. MultipleResultsError when .one() receives more than one row.
    try:
        await pool.one(pgd.select(Room).order_by(Room.room_id.asc()))
    except pgd.errors.MultipleResultsError:
        print("cardinality caught: MultipleResultsError")
        # => cardinality caught: MultipleResultsError

    # 3. QueryBuildError when an invalid query shape is constructed before touching the wire.
    try:
        pgd.fn.grouping_sets()
    except pgd.errors.QueryBuildError:
        print("query build caught: QueryBuildError")
        # => query build caught: QueryBuildError

    # 4. SchemaLintError when registering an invalid class.
    try:
        pgd.Registry(Guest).freeze()
        pgd.Registry(pgd.Table)
    except pgd.errors.SchemaLintError:
        print("schema lint caught: SchemaLintError")
        # => schema lint caught: SchemaLintError

    # 5. Compile INET/CIDR/Interval/LIKE escaping and verify PgInfinity & typed error hierarchy.
    assert issubclass(pgd.errors.DatumVersionMismatchError, pgd.errors.PostgresError)
    assert issubclass(pgd.errors.DeadlockDetectedError, pgd.errors.RetryablePgError)
    assert issubclass(pgd.errors.SerializationFailureError, pgd.errors.RetryablePgError)
    assert issubclass(pgd.errors.UndefinedTableError, pgd.errors.PostgresError)
    assert issubclass(pgd.errors.UndefinedColumnError, pgd.errors.PostgresError)
    assert issubclass(pgd.errors.InFailedSqlTransactionError, pgd.errors.PostgresError)
    assert issubclass(pgd.errors.OnCommitError, (pgd.errors.PgdormError, ExceptionGroup))
    assert issubclass(pgd.errors.AdminShutdownError, pgd.errors.ConnectionLostError)
    assert issubclass(pgd.errors.WireTransportError, pgd.errors.ConnectionLostError)
    assert issubclass(pgd.errors.OutcomeUnknownError, pgd.errors.WireTransportError)
    assert issubclass(pgd.errors.WireTimeoutError, pgd.errors.WireTransportError)
    assert issubclass(pgd.errors.PoolTimeoutError, (pgd.errors.PgdormError, TimeoutError))
    assert issubclass(pgd.errors.UnknownEnumMemberError, (pgd.errors.PgdormError, ValueError))
    assert pgd.types.Interval(months=1, days=15).months == 1
    assert pgd.fn.escape_like("100%_vip") == r"100\%\_vip"
    assert date(2026, 1, 1) < pgd.enums.PgInfinity.POSITIVE
    subnet_q = pgd.select(GatewaySubnet).where(
        GatewaySubnet.host_ip.inet_contained_by(IPv4Network("10.0.0.0/8"))
        & GatewaySubnet.active_window.overlaps(pgd.types.Range(lower=date(2026, 1, 1), upper=None))
    )
    assert "<<" in pgd.compile(subnet_q).sql


async def setup(pool: pgd.Pool) -> tuple[Dormitory, list[Room]]:
    await pool.create_all(*ACT1_TABLES, DoorGateway, RoomAvailability)
    lisbon, rooms, _ = await seed_lisbon_dorm(pool)
    return lisbon, rooms


async def run(pool: pgd.Pool, seed: tuple[Dormitory, list[Room]]) -> None:
    dorm, rooms = seed
    await run_production_doctor(pool)
    await verify_custom_types_and_registry(pool, dorm)
    await cache_room_availability(pool, rooms)
    await demonstrate_typed_error_contracts(pool, dorm)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        seed = await setup(pool)
        await run(pool, seed)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
