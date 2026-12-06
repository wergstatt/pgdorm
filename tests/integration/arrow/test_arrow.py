from datetime import UTC, date, datetime, time
from decimal import Decimal
from ipaddress import IPv4Address
from typing import Any

import polars as pl
import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.arrow.schema import Metric, StageMetric


async def test_arrow_query_and_copy_roundtrip_with_polars(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Metric)

    ts1 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
    ts2 = datetime(2026, 5, 1, 12, 5, 0, tzinfo=UTC)
    ts3 = datetime(2026, 5, 1, 12, 10, 0, tzinfo=UTC)

    # 1. Columnar ingest directly from Polars DataFrame via COPY BINARY (incl. jagged List[str]!)
    input_df = pl.DataFrame(
        {
            "service": ["api", "worker", "api"],
            "code": pl.Series([200, 500, 201], dtype=pl.Int32),
            "active": [True, False, True],
            "value": [1.5, 42.25, 0.75],
            "amount": pl.Series(
                [Decimal("12.34"), Decimal("99.00"), Decimal("0.05")],
                dtype=pl.Decimal(12, 2),
            ),
            "note": ["ok", None, "fast"],
            "tags": [["edge", "v18"], [], ["hot"]],
            "recorded_at": pl.Series([ts1, ts2, ts3], dtype=pl.Datetime("us", "UTC")),
        }
    )

    copied = await pg_db.copy_from_arrow(Metric, input_df)
    assert copied == 3

    # 2. Parameterized Extended Query -> zero-copy Arrow C Stream (Utf8View) -> Polars
    q = (
        pg.select(Metric)
        .where(Metric.service == "api")
        .order_by(Metric.metric_id.asc())
        .tag("arrow.select_api_metrics")
    )
    async with pg_db.trace() as tr:
        stream = await pg_db.arrow(q)
    assert tr.rtts == 1
    assert stream.num_rows == 2
    assert stream.column_names == [
        "metric_id",
        "service",
        "code",
        "active",
        "value",
        "amount",
        "note",
        "tags",
        "recorded_at",
    ]
    api_df = pl.DataFrame(stream)
    assert api_df["service"].to_list() == ["api", "api"]
    assert api_df["code"].to_list() == [200, 201]
    assert api_df["amount"].to_list() == [Decimal("12.34"), Decimal("0.05")]
    assert api_df["tags"].to_list() == [["edge", "v18"], ["hot"]]
    assert api_df["recorded_at"].to_list() == [ts1, ts3]

    # Re-consuming an exhausted ArrowStream raises clearly
    with pytest.raises(ValueError, match="already been consumed"):
        pl.DataFrame(stream)

    # 3. Streaming COPY TO STDOUT (FORMAT BINARY) with batching (batch_size=2 -> 2 batches)
    # Pool.copy_to_arrow() executes directly without a BEGIN READ ONLY/COMMIT wrapper.
    async with pg_db.trace() as copy_tr:
        copy_stream = await pg_db.copy_to_arrow(
            pg.select(Metric).order_by(Metric.metric_id.asc()),
            batch_size=2,
        )
    assert copy_tr.statement_count == 0
    assert copy_stream.num_rows == 3
    assert copy_stream.num_batches == 2
    full_df = pl.DataFrame(copy_stream)
    assert full_df["service"].to_list() == ["api", "worker", "api"]
    assert full_df["note"].to_list() == ["ok", None, "fast"]
    assert full_df["tags"].to_list() == [["edge", "v18"], [], ["hot"]]


async def test_copy_from_arrow_into_temp_table_and_pg19_on_error(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Metric)

    # COPY BINARY into a transaction-scoped `pg_temp` (`ON COMMIT DROP`, PgBouncer-safe!)
    stage_df = pl.DataFrame(
        {
            "service": ["billing", "search"],
            "amount": pl.Series([Decimal("10.00"), Decimal("25.50")], dtype=pl.Decimal(12, 2)),
        }
    )
    async with pg_db.transaction() as tx:
        await tx.stage(StageMetric, [], analyze=False)
        n = await tx.copy_from_arrow(
            StageMetric, stage_df, columns=(StageMetric.service, StageMetric.amount)
        )
        assert n == 2
        staged_stream = await tx.copy_to_arrow(StageMetric)
        staged_back = pl.DataFrame(staged_stream)
        assert staged_back["service"].to_list() == ["billing", "search"]

        # Selected-column COPY TO STDOUT
        proj_stream = await tx.copy_to_arrow(
            pg.select(StageMetric).columns(StageMetric.service).order_by(StageMetric.service.asc())
        )
        assert pl.DataFrame(proj_stream)["service"].to_list() == ["billing", "search"]

    # PG 17/18 `on_error=pg.enums.CopyOnError.IGNORE` skips malformed text rows cleanly
    bad_rows: Any = pl.DataFrame(
        {
            "service": ["ok-row", "bad-row"],
            "code": ["200", "not-an-int"],
            "active": [True, True],
            "value": [1.0, 2.0],
            "amount": ["5.00", "6.00"],
            "note": ["good", "bad"],
            "tags": ["{a}", "{b}"],
            "recorded_at": ["2026-05-01T00:00:00Z", "2026-05-01T00:00:00Z"],
        }
    )
    loaded = await pg_db.copy_from_arrow(Metric, bad_rows, on_error=pg.enums.CopyOnError.IGNORE)
    assert loaded == 1

    # COPY BINARY error guardrails (parameterized, non-table, expressions, non-temp stage)
    with pytest.raises(ValueError, match="parameter-free Select"):
        await pg_db.copy_to_arrow(pg.select(Metric).where(Metric.service == "api"))
    with pytest.raises(ValueError, match="Table-backed Select"):
        await pg_db.copy_to_arrow(pg.select(pg.cte("c_m", pg.select(Metric))))
    with pytest.raises(ValueError, match="column projections"):
        await pg_db.copy_to_arrow(pg.select(Metric).columns(pg.count()))
    with pytest.raises(ValueError, match="No writable columns"):
        await pg_db.copy_from_arrow(Metric, stage_df, columns=())
    with pytest.raises(ValueError, match="temp=True"):
        async with pg_db.pipeline() as bad_pipe:
            bad_pipe.stage(Metric, [])

    # PG 19 `CopyOnError.SET_NULL` is capability-gated on PG 18 and runs live on PG 19
    if not pg_db.is_pg19:
        with pytest.raises(RuntimeError, match="PostgreSQL 19"):
            await pg_db.copy_from_arrow(Metric, bad_rows, on_error=pg.enums.CopyOnError.SET_NULL)
    else:
        assert pg_info.major_version >= 19
        # Make `code` nullable via typed migration op to verify PG 19 ON_ERROR SET_NULL
        await pgm.upgrade_schema(
            pg_db,
            [
                pgm.Migration(
                    version=pgm.new_migration_version(),
                    title="drop_code_nn",
                    ops=(pgm.DropNotNull(table="metric", column="code"),),
                )
            ],
        )
        loaded_19 = await pg_db.copy_from_arrow(
            Metric, bad_rows, on_error=pg.enums.CopyOnError.SET_NULL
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
