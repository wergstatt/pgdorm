from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.arrow.schema import Metric, StageMetric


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
    copy_stream = await pg_db.copy_to_arrow(
        pg.select(Metric).order_by(Metric.metric_id.asc()),
        batch_size=2,
    )
    assert copy_stream.num_rows == 3
    assert copy_stream.num_batches == 2
    full_df = pl.DataFrame(copy_stream)
    assert full_df["service"].to_list() == ["api", "worker", "api"]
    assert full_df["note"].to_list() == ["ok", None, "fast"]
    assert full_df["tags"].to_list() == [["edge", "v18"], [], ["hot"]]

    if pg_info.major_version == 18:
        plan = await pg_db.explain(q, disable_seqscan=True)
        readme_md, schema_svg = render_scenario_readme(
            title="Zero-Copy Arrow C Stream (`__arrow_c_stream__`) & `COPY BINARY`",
            overview=(
                "Bidirectional columnar I/O backed by Apache Arrow Rust FFI (`Utf8View`, "
                "`Decimal128`, `Timestamp(us, UTC)`, jagged `List[str]`): `db.arrow(stmt)` "
                "decodes binary `DataRow` frames directly into an `ArrowStream` PyCapsule "
                "for Polars/PyArrow/DuckDB; `db.copy_to_arrow(...)` streams chunked "
                "`COPY TO STDOUT (FORMAT binary)`; `db.copy_from_arrow(...)` streams any "
                "`__arrow_c_stream__` producer directly into `COPY FROM STDIN (FORMAT binary)` "
                "with PG 19 `on_error='set_null'` capability gating."
            ),
            tables=[Metric],
            records=[
                SpecRecord(
                    test_name="select_api_metrics_arrow",
                    sql=plan.sql,
                    rtts=1,
                    plan_summary=plan.summary(),
                )
            ],
            test_file="test_arrow.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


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

    # PG 17/18 `on_error="ignore"` skips malformed text rows cleanly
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
    loaded = await pg_db.copy_from_arrow(Metric, bad_rows, on_error="ignore")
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

    # PG 19 `on_error="set_null"` is capability-gated on PG 18 and runs live on PG 19
    if not pg_db.is_pg19:
        with pytest.raises(RuntimeError, match="PostgreSQL 19"):
            await pg_db.copy_from_arrow(Metric, bad_rows, on_error="set_null")
    else:
        assert pg_info.major_version >= 19
        # Make `code` nullable via typed migration op to verify PG 19 ON_ERROR SET_NULL
        await pgm.upgrade_schema(
            pg_db,
            [
                pgm.Migration(
                    version="0001_drop_code_nn",
                    name="drop_code_nn",
                    ops=(pgm.drop_not_null(Metric.code),),
                )
            ],
        )
        loaded_19 = await pg_db.copy_from_arrow(Metric, bad_rows, on_error="set_null")
        assert loaded_19 == 2
