# Cookbook: Production readiness checks with pg.doctor, custom types, Registry, and typed errors.

import asyncio
from datetime import date
from ipaddress import IPv4Network
from typing import Annotated, cast

import pgdorm as pg
from _seed import seed_lisbon_dorm
from pgdorm.typing import DoctorCheck, DoctorReport
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, Room, RoomAvailability

SCHEMA = "ex_cookbook_operational_doctor_and_types"


class UpperBadgeCode(pg.TypeDecorator[str, str]):
    """Normalize hardware gateway badge codes to uppercase on bind and read."""

    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().upper()

    def process_result_value(self, value: str) -> str:
        return value.upper()


type BadgeCode = Annotated[str, UpperBadgeCode()]
type MacAddr = Annotated[str, pg.CustomType(pg_type="macaddr")]


class DoorGateway(pg.Table, schema="ops"):
    door_gateway_id: pg.Col[int] = pg.pk()
    dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    badge_code: pg.Col[BadgeCode] = pg.col(unique=True)
    mac_address: pg.Col[MacAddr]


class GatewaySubnet(pg.Table, schema="ops"):
    gateway_subnet_id: pg.Col[int] = pg.pk()
    host_ip: pg.Col[pg.Inet]
    subnet: pg.Col[pg.Cidr]
    active_window: pg.Col[pg.Range[date]]
    wal_lsn: pg.Col[pg.PgLsn]
    last_xid: pg.Col[pg.Xid8]
    rel_oid: pg.Col[pg.Oid8]
    ctid_ref: pg.Col[pg.Tid]


async def run_production_doctor(pool: pg.Pool) -> None:
    # Execute pg.doctor with write_probe=True to verify PG 18 wire, RLS, and staging readiness.
    report: DoctorReport = await pg.doctor(pool, write_probe=True)
    assert isinstance(report, DoctorReport)
    assert all(isinstance(chk, DoctorCheck) for chk in report.checks)
    failed = [c.name for c in report.checks if c.status is pg.enums.CheckStatus.FAIL]
    print(f"doctor ok={report.ok} checks={len(report.checks)} failed={failed}")
    # => doctor ok=True checks=14 failed=[]


async def verify_custom_types_and_registry(pool: pg.Pool, dorm: Dormitory) -> None:
    # Freeze the operational table set in pg.Registry so late schema mutations fail fast.
    registry = pg.Registry(*ACT1_TABLES, DoorGateway)
    frozen = registry.freeze()
    assert frozen.get("door_gateway", schema="ops") is DoorGateway
    print(f"frozen registry tables={len(frozen.tables)}")
    # => frozen registry tables=8

    # Persist and hydrate a DoorGateway using TypeDecorator and CustomType(macaddr).
    gw = await pool.one(
        pg.insert(DoorGateway)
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


async def cache_room_availability(pool: pg.Pool, rooms: list[Room]) -> None:
    # Store and query an unlogged RoomAvailability cache entry without WAL overhead.
    assert RoomAvailability.__pg_unlogged__ is True
    slot = await pool.one(
        pg.insert(RoomAvailability)
        .values(RoomAvailability(room_id=rooms[0].room_id, available_on=date(2026, 7, 1)))
        .returning(RoomAvailability)
    )
    cached = await pool.one(
        pg.select(RoomAvailability).where(
            RoomAvailability.room_availability_id == slot.room_availability_id
        )
    )
    print(
        f"unlogged cache: room={rooms[0].number} on={cached.available_on} "
        f"available={cached.is_available}"
    )
    # => unlogged cache: room=101 on=2026-07-01 available=True


async def demonstrate_typed_error_contracts(pool: pg.Pool, dorm: Dormitory) -> None:
    # 1. NotNullViolationError (subclass of IntegrityError) on NULL required column.
    try:
        await pool.execute(
            pg.insert(DoorGateway).values(
                DoorGateway(
                    dormitory_id=dorm.dormitory_id,
                    badge_code="LIS-GATE-02",
                    mac_address=cast(MacAddr, None),
                )
            )
        )
    except pg.NotNullViolationError as exc:
        assert isinstance(exc, pg.IntegrityError)
        print(f"not-null caught: {type(exc).__name__} ({exc.sqlstate})")
        # => not-null caught: NotNullViolationError (23502)

    # 2. MultipleResultsError when .one() receives more than one row.
    try:
        await pool.one(pg.select(Room).order_by(Room.room_id.asc()))
    except pg.MultipleResultsError:
        print("cardinality caught: MultipleResultsError")
        # => cardinality caught: MultipleResultsError

    # 3. QueryBuildError when an invalid query shape is constructed before touching the wire.
    try:
        pg.grouping_sets()
    except pg.QueryBuildError:
        print("query build caught: QueryBuildError")
        # => query build caught: QueryBuildError

    # 4. SchemaLintError when registering an invalid class.
    try:
        pg.Registry(Guest).freeze()
        pg.Registry(pg.Table)
    except pg.SchemaLintError:
        print("schema lint caught: SchemaLintError")
        # => schema lint caught: SchemaLintError

    # 5. Compile INET/CIDR/Interval/LIKE escaping and verify PgInfinity & typed error hierarchy.
    assert issubclass(pg.DatumVersionMismatchError, pg.PostgresError)
    assert issubclass(pg.InFailedSqlTransactionError, pg.PostgresError)
    assert issubclass(pg.OnCommitError, (pg.PgdormError, ExceptionGroup))
    assert issubclass(pg.OutcomeUnknownError, pg.PgdormError)
    assert issubclass(pg.WireTimeoutError, pg.PgdormError)
    assert pg.Interval(months=1, days=15).months == 1
    assert pg.escape_like("100%_vip") == r"100\%\_vip"
    assert date(2026, 1, 1) < pg.enums.PgInfinity.POSITIVE
    subnet_q = pg.select(GatewaySubnet).where(
        GatewaySubnet.host_ip.inet_contained_by(IPv4Network("10.0.0.0/8"))
        & GatewaySubnet.active_window.overlaps(pg.Range(lower=date(2026, 1, 1), upper=None))
    )
    assert "<<" in pg.compile(subnet_q).sql


async def setup(pool: pg.Pool) -> tuple[Dormitory, list[Room]]:
    await pool.create_all(*ACT1_TABLES, DoorGateway, RoomAvailability)
    lisbon, rooms, _ = await seed_lisbon_dorm(pool)
    return lisbon, rooms


async def run(pool: pg.Pool, seed: tuple[Dormitory, list[Room]]) -> None:
    dorm, rooms = seed
    await run_production_doctor(pool)
    await verify_custom_types_and_registry(pool, dorm)
    await cache_room_availability(pool, rooms)
    await demonstrate_typed_error_contracts(pool, dorm)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        seed = await setup(pool)
        await run(pool, seed)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
