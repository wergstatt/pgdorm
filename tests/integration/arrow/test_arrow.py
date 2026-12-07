from datetime import UTC, date, datetime, time
from decimal import Decimal
from ipaddress import IPv4Address
from typing import Any

import polars as pl
import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.test_support.dorm import DoorEvent, Guest, Species, StageGuestFeed, Task, TaskKind
from tests.test_support.factories import seed_lisbon


async def test_arrow_query_and_copy_roundtrip_with_polars(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    dorm, rooms, _ = await seed_lisbon(dorm_db)
    room_id = rooms[0].room_id

    ts1 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
    ts2 = datetime(2026, 5, 1, 12, 5, 0, tzinfo=UTC)
    ts3 = datetime(2026, 5, 1, 12, 10, 0, tzinfo=UTC)

    # 1. Columnar ingest directly from Polars DataFrame via COPY BINARY (incl. jagged List[str]!)
    input_df = pl.DataFrame(
        {
            "scanned_at": pl.Series([ts1, ts2, ts3], dtype=pl.Datetime("us", "UTC")),
            "dormitory_id": pl.Series([dorm.dormitory_id] * 3, dtype=pl.Int64),
            "room_id": pl.Series([room_id] * 3, dtype=pl.Int64),
            "badge_code": ["api", "worker", "api"],
            "species_type_id": pl.Series(
                [int(Species.SAVANNA), int(Species.PYGMY), int(Species.FOREST)],
                dtype=pl.Int32,
            ),
            "granted": [True, False, True],
            "weight_kg": [1.5, 42.25, 0.75],
            "tariff_eur": pl.Series(
                [Decimal("12.34"), Decimal("99.00"), Decimal("0.05")],
                dtype=pl.Decimal(10, 2),
            ),
            "tags": [["edge", "v18"], [], ["hot"]],
        }
    )

    copied = await dorm_db.copy_from_arrow(DoorEvent, input_df)
    assert copied == 3

    # 2. Parameterized Extended Query -> zero-copy Arrow C Stream (Utf8View) -> Polars
    q = (
        pg.select(DoorEvent)
        .where(DoorEvent.badge_code == "api")
        .order_by(DoorEvent.scanned_at.asc())
        .tag("arrow.select_api_door_events")
    )
    async with dorm_db.trace() as tr:
        stream = await dorm_db.arrow(q)
    assert tr.rtts == 1
    assert stream.num_rows == 2
    assert stream.column_names == [
        "door_event_id",
        "scanned_at",
        "dormitory_id",
        "room_id",
        "badge_code",
        "species_type_id",
        "granted",
        "weight_kg",
        "tariff_eur",
        "tags",
    ]
    api_df = pl.DataFrame(stream)
    assert api_df["badge_code"].to_list() == ["api", "api"]
    assert api_df["species_type_id"].to_list() == [int(Species.SAVANNA), int(Species.FOREST)]
    assert api_df["tariff_eur"].to_list() == [Decimal("12.34"), Decimal("0.05")]
    assert api_df["tags"].to_list() == [["edge", "v18"], ["hot"]]
    assert api_df["scanned_at"].to_list() == [ts1, ts3]

    # Re-consuming an exhausted ArrowStream raises clearly
    with pytest.raises(ValueError, match="already been consumed"):
        pl.DataFrame(stream)

    # 3. Streaming COPY TO STDOUT (FORMAT BINARY) with batching (batch_size=2 -> 2 batches)
    # Pool.copy_to_arrow() executes directly without a BEGIN READ ONLY/COMMIT wrapper.
    async with dorm_db.trace() as copy_tr:
        copy_stream = await dorm_db.copy_to_arrow(
            pg.select(DoorEvent).order_by(DoorEvent.scanned_at.asc()),
            batch_size=2,
        )
    assert copy_tr.statement_count == 0
    assert copy_stream.num_rows == 3
    assert copy_stream.num_batches == 2
    full_df = pl.DataFrame(copy_stream)
    assert full_df["badge_code"].to_list() == ["api", "worker", "api"]
    assert full_df["tags"].to_list() == [["edge", "v18"], [], ["hot"]]

    # 4. Nullable string column round-trip via COPY BINARY on Task.claimed_by
    task_df = pl.DataFrame(
        {
            "task_kind_type_id": pl.Series([int(TaskKind.CLEANING)] * 3, dtype=pl.Int32),
            "room_id": pl.Series([room_id] * 3, dtype=pl.Int64),
            "summary": ["s1", "s2", "s3"],
            "claimed_by": ["ok", None, "fast"],
        }
    )
    assert (
        await dorm_db.copy_from_arrow(
            Task,
            task_df,
            columns=(Task.task_kind_type_id, Task.room_id, Task.summary, Task.claimed_by),
        )
        == 3
    )
    tasks_df = pl.DataFrame(
        await dorm_db.copy_to_arrow(
            pg.select(Task).columns(Task.summary, Task.claimed_by).order_by(Task.summary.asc())
        )
    )
    assert tasks_df["claimed_by"].to_list() == ["ok", None, "fast"]


async def test_copy_from_arrow_into_temp_table_and_pg19_on_error(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    dorm, rooms, _ = await seed_lisbon(dorm_db)
    room_id = rooms[0].room_id

    # COPY BINARY into a transaction-scoped `pg_temp` (`ON COMMIT DROP`, PgBouncer-safe!)
    stage_df = pl.DataFrame(
        {
            "email": ["billing@herd.org", "search@herd.org"],
            "first_name": ["Bill", "Seeker"],
            "last_name": ["Herd", "Herd"],
            "species_type_id": pl.Series(
                [int(Species.SAVANNA), int(Species.PYGMY)], dtype=pl.Int32
            ),
            "preferences": ["{}", "{}"],
        }
    )
    async with dorm_db.transaction() as tx:
        await tx.stage(StageGuestFeed, [], analyze=False)
        n = await tx.copy_from_arrow(
            StageGuestFeed,
            stage_df,
            columns=(
                StageGuestFeed.email,
                StageGuestFeed.first_name,
                StageGuestFeed.last_name,
                StageGuestFeed.species_type_id,
                StageGuestFeed.preferences,
            ),
        )
        assert n == 2
        staged_stream = await tx.copy_to_arrow(StageGuestFeed)
        staged_back = pl.DataFrame(staged_stream)
        assert staged_back["email"].to_list() == ["billing@herd.org", "search@herd.org"]

        # Selected-column COPY TO STDOUT
        proj_stream = await tx.copy_to_arrow(
            pg.select(StageGuestFeed)
            .columns(StageGuestFeed.email)
            .order_by(StageGuestFeed.email.asc())
        )
        assert pl.DataFrame(proj_stream)["email"].to_list() == [
            "billing@herd.org",
            "search@herd.org",
        ]

    # PG 17/18 `on_error=pg.enums.CopyOnError.IGNORE` skips malformed text rows cleanly
    bad_rows: Any = pl.DataFrame(
        {
            "scanned_at": ["2026-05-01T00:00:00Z", "2026-05-01T00:05:00Z"],
            "dormitory_id": [dorm.dormitory_id, dorm.dormitory_id],
            "room_id": [room_id, room_id],
            "badge_code": ["ok-row", "bad-row"],
            "species_type_id": [str(int(Species.SAVANNA)), "not-an-int"],
            "granted": [True, True],
            "weight_kg": [1.0, 2.0],
            "tariff_eur": ["5.00", "6.00"],
            "tags": ["{a}", "{b}"],
        }
    )
    loaded = await dorm_db.copy_from_arrow(
        DoorEvent, bad_rows, on_error=pg.enums.CopyOnError.IGNORE
    )
    assert loaded == 1

    # COPY BINARY error guardrails (parameterized, non-table, expressions, non-temp stage)
    with pytest.raises(ValueError, match="parameter-free Select"):
        await dorm_db.copy_to_arrow(pg.select(DoorEvent).where(DoorEvent.badge_code == "api"))
    c_de = pg.cte("c_de", pg.select(DoorEvent))
    with pytest.raises(ValueError, match="Table-backed Select"):
        await dorm_db.copy_to_arrow(pg.select(c_de).columns(c_de.col("badge_code")))
    with pytest.raises(ValueError, match="column projections"):
        await dorm_db.copy_to_arrow(pg.select(DoorEvent).columns(pg.count()))
    with pytest.raises(ValueError, match="No writable columns"):
        await dorm_db.copy_from_arrow(DoorEvent, stage_df, columns=())
    with pytest.raises(ValueError, match="temp=True"):
        async with dorm_db.pipeline() as bad_pipe:
            bad_pipe.stage(DoorEvent, [])

    # PG 19 `CopyOnError.SET_NULL` is capability-gated on PG 18 and runs live on PG 19
    bad_guest_rows: Any = pl.DataFrame(
        {
            "email": ["setnull-ok@herd.org", "setnull-bad@herd.org"],
            "first_name": ["Ok", "Bad"],
            "last_name": ["Herd", "Herd"],
            "birth_date": ["2020-01-01", "not-a-date"],
            "preferences": ["{}", "{}"],
        }
    )
    guest_cols = (
        Guest.email,
        Guest.first_name,
        Guest.last_name,
        Guest.birth_date,
        Guest.preferences,
    )
    if not dorm_db.is_pg19:
        with pytest.raises(RuntimeError, match="PostgreSQL 19"):
            await dorm_db.copy_from_arrow(
                Guest,
                bad_guest_rows,
                columns=guest_cols,
                on_error=pg.enums.CopyOnError.SET_NULL,
            )
    else:
        assert pg_info.major_version >= 19
        loaded_19 = await dorm_db.copy_from_arrow(
            Guest,
            bad_guest_rows,
            columns=guest_cols,
            on_error=pg.enums.CopyOnError.SET_NULL,
        )
        assert loaded_19 == 2


async def test_copy_from_arrow_temporal_and_inet_columns(pg_db: TestDB) -> None:
    """COPY BINARY from Arrow supports Date, naive Timestamp, Time, and Inet columns."""

    class TemporalLog(pg.Table, schema="public"):
        temporal_log_id: pg.Col[int] = pg.pk(default=pg.identity())
        event_day: pg.Col[date] = pg.col()
        event_time: pg.Col[time] = pg.col()
        naive_ts: pg.Col[pg.Timestamp] = pg.col()
        client_ip: pg.Col[IPv4Address] = pg.col()

    await pg_db.create_all(TemporalLog)

    df = pl.DataFrame(
        {
            "event_day": pl.Series([date(2026, 6, 15), date(1999, 12, 31)], dtype=pl.Date),
            "event_time": pl.Series([time(9, 30, 15, 500_000), time(23, 59, 59)], dtype=pl.Time),
            "naive_ts": pl.Series(
                [datetime(2026, 6, 15, 9, 30, 15), datetime(2000, 1, 1, 0, 0, 0)],
                dtype=pl.Datetime("us"),
            ),
            "client_ip": ["10.0.0.1", "192.168.1.42"],
        }
    )
    copied = await pg_db.copy_from_arrow(TemporalLog, df)
    assert copied == 2

    rows = await pg_db.all(pg.select(TemporalLog).order_by(TemporalLog.temporal_log_id.asc()))
    assert [r.event_day for r in rows] == [date(2026, 6, 15), date(1999, 12, 31)]
    assert [r.event_time for r in rows] == [time(9, 30, 15, 500_000), time(23, 59, 59)]
    assert [r.naive_ts for r in rows] == [
        datetime(2026, 6, 15, 9, 30, 15),
        datetime(2000, 1, 1, 0, 0, 0),
    ]
    assert [str(r.client_ip) for r in rows] == ["10.0.0.1", "192.168.1.42"]
