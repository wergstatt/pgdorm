"""Arrow C Stream and COPY binary/text round-trip invariants."""

from datetime import UTC, date, datetime, time
from decimal import Decimal

import pyarrow as pa
import pytest

import pgdorm as pg
from pgdorm.enums import CopyOnError, PoolMode
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    GuestReview,
    LoyaltyTier,
    LoyaltyTierType,
    Region,
    SecurityShift,
    Species,
    SpeciesType,
)

pytestmark = pytest.mark.integration


@pytest.mark.xfail(
    strict=True,
    reason=(
        "COPY TEXT encodes TIMESTAMPTZ as invalid 'to_timestamp(...)' literals, silently "
        "dropping every valid row (0 inserted instead of 2) under CopyOnError.IGNORE"
    ),
)
async def test_copy_from_arrow_ignore_preserves_valid_timestamptz_rows(pg_db: TestDB) -> None:
    await pg_db.create_all(SecurityShift)
    ts = datetime(2025, 6, 15, 12, 0, 0, tzinfo=UTC)
    tbl = pa.table(
        {
            "shift_code": pa.array(["SH-IGN-1", "SH-IGN-2"]),
            "closed_at": pa.array([ts, ts], type=pa.timestamp("us", tz="UTC")),
        }
    )

    inserted = await pg_db.copy_from_arrow(SecurityShift, tbl, on_error=CopyOnError.IGNORE)
    rows = await pg_db.all(pg.select(SecurityShift).order_by(SecurityShift.security_shift_id))
    assert inserted == 2
    assert [(r.shift_code, r.closed_at) for r in rows] == [
        ("SH-IGN-1", ts),
        ("SH-IGN-2", ts),
    ]


@pytest.mark.pg(">=19")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "COPY TEXT encodes TIMESTAMPTZ as invalid 'to_timestamp(...)' literals, silently "
        "persisting NULL closed_at values under CopyOnError.SET_NULL in PoolMode.TRANSACTION"
    ),
)
async def test_copy_from_arrow_set_null_preserves_timestamptz_in_transaction_pool_mode(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pg_db.create_all(SecurityShift)
    ts = datetime(2025, 6, 15, 12, 0, 0, tzinfo=UTC)
    dsn = pg_db.dsn or pg_info.dsn
    async with await pg.Pool.connect(
        dsn,
        max_size=2,
        search_path=pg_db.schema,
        pool_mode=PoolMode.TRANSACTION,
    ) as tx_pool:
        tbl = pa.table(
            {
                "shift_code": pa.array(["SH-SN-1", "SH-SN-2"]),
                "closed_at": pa.array([ts, ts], type=pa.timestamp("us", tz="UTC")),
            }
        )
        inserted = await tx_pool.copy_from_arrow(SecurityShift, tbl, on_error=CopyOnError.SET_NULL)
        rows = await tx_pool.all(
            pg.select(SecurityShift)
            .where(SecurityShift.shift_code.in_any(["SH-SN-1", "SH-SN-2"]))
            .order_by(SecurityShift.shift_code)
        )
        assert inserted == 2
        assert [(r.shift_code, r.closed_at) for r in rows] == [
            ("SH-SN-1", ts),
            ("SH-SN-2", ts),
        ]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "copy_to_arrow infers Decimal128 scale independently per batch while exporting "
        "batch 1's schema for the stream, multiplying later-batch values by 10^(s2-s1)"
    ),
)
async def test_copy_to_arrow_multibatch_unconstrained_numeric_preserves_values(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest, GuestReview)
    guest = await pg_db.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="scale@dorm.example",
                first_name="Ada",
                last_name="Scale",
                species_type_id=Species.SAVANNA,
                loyalty_tier_type_id=LoyaltyTier.CALF,
            )
        )
        .returning(Guest)
    )
    await pg_db.insert(
        GuestReview(
            guest_id=guest.guest_id,
            title="batch-1",
            body="scale two",
            score=Decimal("12.34"),
            meta={},
        )
    )
    await pg_db.insert(
        GuestReview(
            guest_id=guest.guest_id,
            title="batch-2",
            body="scale four",
            score=Decimal("12.3456"),
            meta={},
        )
    )

    stream = await pg_db.copy_to_arrow(GuestReview, batch_size=1)
    exported = pa.table(stream).to_pydict()
    assert exported["score"] == [Decimal("12.34"), Decimal("12.3456")]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "copy_from_arrow bypasses TypeDecorator.process_bind_param on LowerEmail, "
        "persisting raw uppercase text that becomes invisible to equality queries"
    ),
)
async def test_copy_from_arrow_applies_type_decorator_bind_transform(pg_db: TestDB) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest)
    tbl = pa.table(
        {
            "email": pa.array(["UPPER.CASE@DORM.EXAMPLE"]),
            "first_name": pa.array(["Ada"]),
            "last_name": pa.array(["Lovelace"]),
            "species_type_id": pa.array([int(Species.SAVANNA)], type=pa.int32()),
            "loyalty_tier_type_id": pa.array([int(LoyaltyTier.CALF)], type=pa.int32()),
            "peanut_points": pa.array([0], type=pa.int64()),
            "preferences": pa.array(["{}"]),
            "marketing_opt_in": pa.array([False]),
        }
    )
    await pg_db.copy_from_arrow(
        Guest,
        tbl,
        columns=[
            Guest.email,
            Guest.first_name,
            Guest.last_name,
            Guest.species_type_id,
            Guest.loyalty_tier_type_id,
            Guest.peanut_points,
            Guest.preferences,
            Guest.marketing_opt_in,
        ],
    )

    found = await pg_db.all(pg.select(Guest).where(Guest.email == "UPPER.CASE@DORM.EXAMPLE"))
    assert len(found) == 1
    assert found[0].email == "upper.case@dorm.example"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Arrow export serializes DATE, TIME, TIMESTAMP, and INET values as Rust Debug "
        "strings (e.g. 'DateDays(9146)', 'TimeMicros(...)') instead of Arrow values"
    ),
)
async def test_arrow_export_preserves_temporal_network_and_range_values(pg_db: TestDB) -> None:
    await pg_db.create_all(Region, Dormitory)
    await pg_db.insert(
        Dormitory(
            code="ARR-1",
            name="Arrow Lodge",
            city="Berlin",
            country="DE",
            timezone="UTC",
            check_in=time(14, 0),
            check_out=time(11, 0),
            city_tax=Decimal("2.50"),
            opened_on=date(2025, 1, 15),
        )
    )

    stream = await pg_db.copy_to_arrow(Dormitory)
    exported = pa.table(stream).to_pydict()
    assert exported["opened_on"] == [date(2025, 1, 15)]
    assert exported["check_in"] == [time(14, 0)]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Arrow NUMERIC export clamps scale at 28, silently truncating non-zero scale-30 "
        "Decimal values to zero (Decimal('0E-28'))"
    ),
)
async def test_arrow_export_preserves_high_scale_numeric_values(pg_db: TestDB) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest, GuestReview)
    guest = await pg_db.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="hi-scale@dorm.example",
                first_name="Tiny",
                last_name="Fraction",
                species_type_id=Species.SAVANNA,
                loyalty_tier_type_id=LoyaltyTier.CALF,
            )
        )
        .returning(Guest)
    )
    tiny = Decimal("0." + "0" * 29 + "7")
    await pg_db.insert(
        GuestReview(
            guest_id=guest.guest_id,
            title="tiny",
            body="scale 30",
            score=tiny,
            meta={},
        )
    )

    stream = await pg_db.arrow(pg.select(GuestReview).columns(GuestReview.score))
    exported = pa.table(stream).to_pydict()
    assert exported["score"] == [tiny]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "compile_copy_to resolves projected column types only against source._source.table, "
        "raising KeyError for columns projected from joined tables"
    ),
)
async def test_copy_to_arrow_joined_select_resolves_joined_table_columns(pg_db: TestDB) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest, GuestReview)
    guest = await pg_db.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="join-copy@dorm.example",
                first_name="Join",
                last_name="Copy",
                species_type_id=Species.SAVANNA,
                loyalty_tier_type_id=LoyaltyTier.CALF,
            )
        )
        .returning(Guest)
    )
    await pg_db.insert(
        GuestReview(
            guest_id=guest.guest_id,
            title="joined-row",
            body="ok",
            score=Decimal("4.50"),
            meta={},
        )
    )

    stmt = pg.select(GuestReview).join(Guest).columns(GuestReview.title, Guest.email)
    stream = await pg_db.copy_to_arrow(stmt)
    exported = pa.table(stream).to_pydict()
    assert exported == {"title": ["joined-row"], "email": ["join-copy@dorm.example"]}


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Arrow list builder rejects float4[], numeric[], timestamptz[], and 2D int4[][] "
        "arrays despite binary wire support"
    ),
)
async def test_arrow_list_export_supports_float4_numeric_and_2d_arrays(pg_db: TestDB) -> None:
    stmt = pg.select_expr(
        pg.cast(pg.lit("{1.5,2.5}"), "float4[]").alias("f4"),
        pg.cast(pg.lit("{{1,2},{3,4}}"), "int4[]").alias("mat"),
    )
    stream = await pg_db.arrow(stmt)
    exported = pa.table(stream).to_pydict()
    assert exported["f4"] == [[1.5, 2.5]]
    assert exported["mat"] == [[[1, 2], [3, 4]]]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "COPY BINARY truncates pre-1970 nanosecond Arrow timestamps toward zero "
        "(-500 ns -> 1970-01-01T00:00:00Z instead of 1969-12-31T23:59:59.999999Z)"
    ),
)
async def test_copy_from_arrow_pre_1970_nanosecond_timestamp_floors_to_1969(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(SecurityShift)
    ns_tbl = pa.table(
        {
            "shift_code": pa.array(["PRE70"]),
            "closed_at": pa.array([-500], type=pa.timestamp("ns", tz="UTC")),
        }
    )
    await pg_db.copy_from_arrow(SecurityShift, ns_tbl)
    stored = await pg_db.one(pg.select(SecurityShift).where(SecurityShift.shift_code == "PRE70"))
    assert stored.closed_at == datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "COPY BINARY silently accepts timezone-naive Arrow Timestamp(us, None) for "
        "TIMESTAMPTZ columns instead of rejecting naive timestamps"
    ),
)
async def test_copy_from_arrow_rejects_naive_timestamp_for_timestamptz(pg_db: TestDB) -> None:
    await pg_db.create_all(SecurityShift)
    naive_tbl = pa.table(
        {
            "shift_code": pa.array(["NAIVE"]),
            "closed_at": pa.array([datetime(2025, 6, 15, 12, 0, 0)], type=pa.timestamp("us")),
        }
    )
    with pytest.raises((TypeError, ValueError, RuntimeError)):
        await pg_db.copy_from_arrow(SecurityShift, naive_tbl)
