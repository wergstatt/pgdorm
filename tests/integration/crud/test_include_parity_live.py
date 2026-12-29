"""Live PostgreSQL parity tests for unified columnar `Select.include()` with `ROW(...)` arrays."""

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network
from uuid import UUID

import pgdorm as pgd
from pgdorm.model import Box, Interval, Point, Range, TableInfo
from pgdorm.testing import TestDB, assert_wire
from tests.test_support.model_fixtures import (
    IncludeDistinctItem,
    IncludeParityItem,
    IncludeParityLink,
    IncludeParityParent,
    ProfilePrefs,
    ReadParityKindType,
)

_REG = pgd.Registry(
    ReadParityKindType,
    IncludeParityParent,
    IncludeParityItem,
    IncludeParityLink,
    IncludeDistinctItem,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParentItems:
    name: str
    items: list[IncludeParityItem]


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParentDistinctItems:
    name: str
    items: list[IncludeDistinctItem]


def _assert_value_eq(ref: object, got: object, *, label: str) -> None:
    assert type(got) is type(ref), f"{label}: {type(got).__name__} != {type(ref).__name__}"
    if isinstance(ref, float) and math.isnan(ref):
        assert isinstance(got, float)
        assert math.isnan(got), f"{label}: expected NaN, got {got!r}"
        return
    if isinstance(ref, list):
        assert isinstance(got, list)
        assert len(got) == len(ref), f"{label}: len {len(got)} != {len(ref)}"
        for idx, (a, b) in enumerate(zip(ref, got, strict=True)):
            _assert_value_eq(a, b, label=f"{label}[{idx}]")
        return
    assert got == ref, f"{label}: {got!r} != {ref!r}"


def _assert_item_parity(ref: pgd.Table, got: pgd.Table, *, label: str) -> None:
    assert type(got) is type(ref)
    for col_name in TableInfo.of(type(ref)).columns:
        _assert_value_eq(
            getattr(ref, col_name), getattr(got, col_name), label=f"{label}.{col_name}"
        )


async def test_include_preserves_exact_values_and_types_across_all_modes_live(
    pg_db: TestDB,
) -> None:
    """`include()` matches plain `select()` for plain, limit=, on=, through=, and empty parents."""
    await pg_db.create_all(_REG)

    p_rich = await pg_db.insert(IncludeParityParent(name="rich"))
    p_empty = await pg_db.insert(IncludeParityParent(name="empty"))

    u1 = UUID("11111111-2222-3333-4444-555555555555")
    u2 = UUID("66666666-7777-8888-9999-aaaaaaaaaaaa")
    t1 = datetime(2026, 1, 1, 10, 30, tzinfo=UTC)
    t2 = datetime(2026, 6, 15, 22, 45, 30, 123456, tzinfo=UTC)
    big_dec = Decimal("12345678901234.56789")
    neg_dec = Decimal("-98765432109876.54321")

    item_rows = [
        IncludeParityItem(
            include_parity_parent_id=p_rich.include_parity_parent_id,
            code="ALPHA",
            prefs=ProfilePrefs(theme="Dark", alerts=False, tags=["x"]),
            amount=big_dec,
            ratio=float("inf"),
            stay=timedelta(days=2, hours=3, minutes=4),
            cal_span=Interval(months=14, days=3, microseconds=500_000),
            raw_bytes=b"\x00\xde\xad\xbe\xef",
            uid=u1,
            host_ip=IPv4Address("10.1.2.3"),
            net_cidr=IPv4Network("10.0.0.0/8"),
            on_date=date(2026, 3, 15),
            at_time=time(14, 30, 15, 250000),
            read_parity_kind_type_id=ReadParityKindType.CARD,
            tags=["a"],
            opt_ints=[1],
            fees=[Decimal("1.10"), big_dec],
            stamps=[t1],
            uids=[u1],
            blobs=[b"\xca\xfe"],
            spans=[Range(1, 5)],
            pts=[Point(1.5, -2.5)],
            bxs=[Box.from_bounds(0, 0, 10, 10)],
        ),
        IncludeParityItem(
            include_parity_parent_id=p_rich.include_parity_parent_id,
            code="BETA",
            prefs=ProfilePrefs(theme="Light", alerts=True, tags=[]),
            amount=neg_dec,
            ratio=float("nan"),
            stay=timedelta(seconds=42),
            cal_span=Interval(months=-2, days=-1, microseconds=-1000),
            raw_bytes=b"",
            uid=u2,
            host_ip=IPv4Address("192.168.1.1"),
            net_cidr=IPv4Network("192.168.0.0/16"),
            on_date=date(2026, 12, 31),
            at_time=time(0, 0, 0),
            read_parity_kind_type_id=ReadParityKindType.BANK,
            tags=["b", "c"],  # different length from row 1
            opt_ints=None,  # NULL array
            fees=[],  # empty array
            stamps=[t1, t2],
            uids=[],
            blobs=[b"\x01", b"\x02\x03"],
            spans=[Range(2, 6), Range(10, 20)],
            pts=[Point(3.0, 4.0), Point(5.0, 6.0)],
            bxs=[],
        ),
        IncludeParityItem(
            include_parity_parent_id=p_rich.include_parity_parent_id,
            code="GAMMA",
            prefs=ProfilePrefs(theme="Auto", alerts=True, tags=["z"]),
            amount=Decimal("0.00001"),
            ratio=float("-inf"),
            stay=timedelta(0),
            cal_span=Interval(days=5),
            raw_bytes=b"\xff",
            uid=u1,
            host_ip=IPv4Address("127.0.0.1"),
            net_cidr=IPv4Network("127.0.0.0/8"),
            on_date=date(2026, 7, 4),
            at_time=time(23, 59, 59),
            read_parity_kind_type_id=ReadParityKindType.CARD,
            tags=[],  # empty array
            opt_ints=[7, 8, 9],
            fees=[Decimal("42.00")],
            stamps=[],
            uids=[u1, u2],
            blobs=[],
            spans=[],
            pts=[],
            bxs=[Box.from_bounds(-5, -5, 5, 5)],
        ),
    ]
    created_items = await pg_db.insert_many(item_rows)
    await pg_db.insert_many(
        [
            IncludeParityLink(
                include_parity_parent_id=p_rich.include_parity_parent_id,
                include_parity_item_id=item.include_parity_item_id,
            )
            for item in created_items
        ]
    )

    ref_items = await pg_db.all(
        pgd.select(IncludeParityItem).order_by(IncludeParityItem.include_parity_item_id.asc())
    )
    assert len(ref_items) == 3
    assert ref_items[0].amount == big_dec
    assert math.isinf(ref_items[0].ratio)
    assert ref_items[0].ratio > 0
    assert math.isnan(ref_items[1].ratio)
    assert math.isinf(ref_items[2].ratio)
    assert ref_items[2].ratio < 0

    modes = (
        (
            "plain",
            pgd.select(IncludeParityParent)
            .include(
                pgd.include(
                    IncludeParityItem,
                    alias="items",
                    order_by=IncludeParityItem.include_parity_item_id.asc(),
                )
            )
            .order_by(IncludeParityParent.include_parity_parent_id.asc())
            .into(_ParentItems),
            3,
        ),
        (
            "limit",
            pgd.select(IncludeParityParent)
            .include(
                pgd.include(
                    IncludeParityItem,
                    alias="items",
                    order_by=IncludeParityItem.include_parity_item_id.asc(),
                    limit=2,
                )
            )
            .order_by(IncludeParityParent.include_parity_parent_id.asc())
            .into(_ParentItems),
            2,
        ),
        (
            "on",
            pgd.select(IncludeParityParent)
            .include(
                pgd.include(
                    IncludeParityItem,
                    alias="items",
                    on=IncludeParityItem.include_parity_parent_id
                    == IncludeParityParent.include_parity_parent_id,
                    order_by=IncludeParityItem.include_parity_item_id.asc(),
                )
            )
            .order_by(IncludeParityParent.include_parity_parent_id.asc())
            .into(_ParentItems),
            3,
        ),
        (
            "through",
            pgd.select(IncludeParityParent)
            .include(
                pgd.include(
                    IncludeParityItem,
                    through=IncludeParityLink,
                    alias="items",
                    order_by=IncludeParityItem.include_parity_item_id.asc(),
                )
            )
            .order_by(IncludeParityParent.include_parity_parent_id.asc())
            .into(_ParentItems),
            3,
        ),
        (
            "through_limit",
            pgd.select(IncludeParityParent)
            .include(
                pgd.include(
                    IncludeParityItem,
                    through=IncludeParityLink,
                    alias="items",
                    order_by=IncludeParityItem.include_parity_item_id.asc(),
                    limit=2,
                )
            )
            .order_by(IncludeParityParent.include_parity_parent_id.asc())
            .into(_ParentItems),
            2,
        ),
    )

    for label, query, expected_count in modes:
        async with assert_wire(pg_db, rtts=1):
            got = await pg_db.all(query)
        assert [row.name for row in got] == ["rich", "empty"]
        assert got[1].items == []
        assert len(got[0].items) == expected_count
        for idx in range(expected_count):
            _assert_item_parity(ref_items[idx], got[0].items[idx], label=f"{label}[{idx}]")
    assert p_empty.name == "empty"


async def test_distinct_include_with_ragged_empty_and_null_arrays_live(pg_db: TestDB) -> None:
    """`select(P).distinct().include(C)` handles same-len, ragged, empty, and NULL arrays."""
    await pg_db.create_all(_REG)
    big_dec = Decimal("12345678901234.56789")
    cases = (
        ("same_len", [(["a"], [1]), (["b"], [2])]),
        ("ragged", [(["a"], [1]), (["b", "c"], [2, 3, 4])]),
        ("empty_arr", [([], []), (["x"], [])]),
        ("null_arr", [(["a"], None), (["b", "c"], [1])]),
        ("no_children", []),
    )
    for name, child_specs in cases:
        parent = await pg_db.insert(IncludeParityParent(name=name))
        for tags, opt_ints in child_specs:
            await pg_db.insert(
                IncludeDistinctItem(
                    include_parity_parent_id=parent.include_parity_parent_id,
                    amount=big_dec,
                    tags=tags,
                    opt_ints=opt_ints,
                )
            )
        ref = await pg_db.all(
            pgd.select(IncludeDistinctItem)
            .where(IncludeDistinctItem.include_parity_parent_id == parent.include_parity_parent_id)
            .order_by(IncludeDistinctItem.include_distinct_item_id.asc())
        )
        for mode_name, base_q in (
            ("plain", pgd.select(IncludeParityParent)),
            ("distinct", pgd.select(IncludeParityParent).distinct()),
        ):
            q = (
                base_q.where(
                    IncludeParityParent.include_parity_parent_id == parent.include_parity_parent_id
                )
                .include(
                    pgd.include(
                        IncludeDistinctItem,
                        alias="items",
                        order_by=IncludeDistinctItem.include_distinct_item_id.asc(),
                    )
                )
                .into(_ParentDistinctItems)
            )
            async with assert_wire(pg_db, rtts=1):
                got = await pg_db.one(q)
            assert got.name == name
            assert len(got.items) == len(ref)
            for idx, (r_item, g_item) in enumerate(zip(ref, got.items, strict=True)):
                _assert_item_parity(r_item, g_item, label=f"{name}/{mode_name}[{idx}]")
