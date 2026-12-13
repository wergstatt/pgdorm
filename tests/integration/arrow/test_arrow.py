from collections.abc import Iterator
from datetime import UTC, date, datetime, time
from decimal import Decimal
from ipaddress import IPv4Address
from typing import Any

import polars as pl
import pyarrow as pa
import pytest

import pgdorm as pg
from pgdorm.runtime import ReadPool
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.test_support.dorm import (
    DoorEvent,
    Guest,
    Species,
    StageGuestFeed,
    Task,
    TaskKind,
)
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


async def test_stream_copy_to_arrow_and_lazy_copy_from_arrow(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    dorm, rooms, _ = await seed_lisbon(dorm_db)
    room_id = rooms[0].room_id
    ts = datetime(2026, 6, 1, 8, 0, 0, tzinfo=UTC)

    schema = pa.schema(
        [
            ("scanned_at", pa.timestamp("us", tz="UTC")),
            ("dormitory_id", pa.int64()),
            ("room_id", pa.int64()),
            ("badge_code", pa.string()),
            ("species_type_id", pa.int32()),
            ("granted", pa.bool_()),
            ("weight_kg", pa.float64()),
            ("tariff_eur", pa.decimal128(10, 2)),
            ("tags", pa.list_(pa.string())),
        ]
    )
    yielded_batches = 0

    def _lazy_gen() -> Iterator[pa.RecordBatch]:
        nonlocal yielded_batches
        # Include an empty 0-row batch plus 3 data batches of 2 rows each (= 6 rows)
        yield pa.RecordBatch.from_arrays([pa.array([], type=f.type) for f in schema], schema=schema)
        for chunk_idx in range(3):
            yielded_batches += 1
            base = chunk_idx * 2
            yield pa.RecordBatch.from_arrays(
                [
                    pa.array([ts, ts], type=pa.timestamp("us", tz="UTC")),
                    pa.array([dorm.dormitory_id, dorm.dormitory_id], type=pa.int64()),
                    pa.array([room_id, room_id], type=pa.int64()),
                    pa.array([f"b-{base}", f"b-{base + 1}"], type=pa.string()),
                    pa.array([int(Species.SAVANNA), int(Species.PYGMY)], type=pa.int32()),
                    pa.array([True, False], type=pa.bool_()),
                    pa.array([1.25, 2.5], type=pa.float64()),
                    pa.array([Decimal("10.00"), Decimal("20.00")], type=pa.decimal128(10, 2)),
                    pa.array([["s1"], ["s2"]], type=pa.list_(pa.string())),
                ],
                schema=schema,
            )

    reader = pa.RecordBatchReader.from_batches(schema, _lazy_gen())
    assert yielded_batches == 0
    copied = await dorm_db.copy_from_arrow(DoorEvent, reader)
    assert copied == 6
    assert yielded_batches == 3

    # Failing lazy producer aborts COPY IN cleanly and leaves the pool healthy
    def _failing_gen() -> Iterator[pa.RecordBatch]:
        yield pa.RecordBatch.from_arrays(
            [
                pa.array([ts], type=pa.timestamp("us", tz="UTC")),
                pa.array([dorm.dormitory_id], type=pa.int64()),
                pa.array([room_id], type=pa.int64()),
                pa.array(["abort-row"], type=pa.string()),
                pa.array([int(Species.SAVANNA)], type=pa.int32()),
                pa.array([True], type=pa.bool_()),
                pa.array([1.0], type=pa.float64()),
                pa.array([Decimal("1.00")], type=pa.decimal128(10, 2)),
                pa.array([[]], type=pa.list_(pa.string())),
            ],
            schema=schema,
        )
        raise RuntimeError("boom mid-stream")

    with pytest.raises((RuntimeError, ValueError), match="boom mid-stream"):
        await dorm_db.copy_from_arrow(
            DoorEvent, pa.RecordBatchReader.from_batches(schema, _failing_gen())
        )

    # 1. Pool pull-based stream_copy_to_arrow with batch_size=2 -> 3 independent batches
    seen_codes: list[str] = []
    batch_sizes: list[int] = []
    async for batch in dorm_db.stream_copy_to_arrow(
        pg.select(DoorEvent).columns(DoorEvent.badge_code).order_by(DoorEvent.badge_code.asc()),
        batch_size=2,
    ):
        assert batch.num_batches == 1
        batch_sizes.append(batch.num_rows)
        seen_codes.extend(pl.DataFrame(batch)["badge_code"].to_list())
    assert batch_sizes == [2, 2, 2]
    assert seen_codes == [f"b-{i}" for i in range(6)]

    # 2. Early exit via `async with` closes cleanly and leaves pool usable
    async with dorm_db.stream_copy_to_arrow(DoorEvent, batch_size=2) as stream:
        first = await anext(stream)
        assert first.num_rows == 2
    assert await dorm_db.one(pg.select_expr(pg.lit(1))) == (1,)

    # 3. Transaction stream_copy_to_arrow + early break auto-drains before next tx query
    async with dorm_db.transaction() as tx:
        tx_stream = tx.stream_copy_to_arrow(DoorEvent, batch_size=2)
        first_tx = await anext(tx_stream)
        assert first_tx.num_rows == 2
        await tx_stream.aclose()
        assert await tx.one(pg.select_expr(pg.lit(2))) == (2,)

    # 4. ReadPool stream_copy_to_arrow wraps in BEGIN READ ONLY and cleans up on close
    ro_pool = await ReadPool.connect(dorm_db.dsn, max_size=2, pool_mode=pg_info.pool_mode)
    try:
        ro_total = 0
        async for ro_batch in ro_pool.stream_copy_to_arrow(DoorEvent, batch_size=3):
            ro_total += ro_batch.num_rows
        assert ro_total == 6
        await ro_pool.stream_copy_to_arrow(DoorEvent).aclose()
    finally:
        await ro_pool.close()

    # 5. batch_size=0 raises cleanly and closes stream
    with pytest.raises(ValueError, match="batch_size must be >= 1"):
        async for _ in dorm_db.stream_copy_to_arrow(DoorEvent, batch_size=0):
            pass


async def test_tx_stage_arrow_and_set_oriented_merge(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await seed_lisbon(dorm_db)

    stage_df = pl.DataFrame(
        {
            "email": ["arrow1@herd.org", "arrow2@herd.org"],
            "first_name": ["Arrow", "Stream"],
            "last_name": ["One", "Two"],
            "species_type_id": pl.Series(
                [int(Species.SAVANNA), int(Species.FOREST)], dtype=pl.Int32
            ),
            "preferences": ["{}", "{}"],
        }
    )
    stage_cols = (
        StageGuestFeed.email,
        StageGuestFeed.first_name,
        StageGuestFeed.last_name,
        StageGuestFeed.species_type_id,
        StageGuestFeed.preferences,
    )

    # 1. ON COMMIT DROP temp table (works on both Direct & PgBouncer Transaction pooling!)
    async with dorm_db.transaction() as tx:
        staged = await tx.stage_arrow(
            StageGuestFeed,
            stage_df,
            columns=stage_cols,
            index_on=(StageGuestFeed.email,),
            analyze=True,
        )
        assert staged == 2
        merged = await tx.all(
            pg.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_matched_update(first_name=StageGuestFeed.first_name)
            .when_not_matched_insert(by_name=True)
            .returning(pg.merge_action(), Guest.email)
        )
    assert sorted(merged) == [("INSERT", "arrow1@herd.org"), ("INSERT", "arrow2@herd.org")]

    # 2. analyze=False with no index skips post-COPY pipeline cleanly
    async with dorm_db.transaction() as tx:
        staged2 = await tx.stage_arrow(StageGuestFeed, stage_df, columns=stage_cols, analyze=False)
        assert staged2 == 2

    # 3. Non-temp table is rejected clearly
    async with dorm_db.transaction() as tx:
        with pytest.raises(ValueError, match="temp=True"):
            await tx.stage_arrow(Guest, stage_df)
