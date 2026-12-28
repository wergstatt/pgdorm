"""Unit tests for strict `pg.enums.*` StrEnum static & runtime enforcement."""

from datetime import UTC, date, datetime
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import typing as pgt
from pgdorm._compat import frozendict
from pgdorm.query._internal import compile_stage_batch
from tests.test_support.dorm import Region, StageGuestFeed


@pytest.mark.unit
@pytest.mark.negative_guardrail
def test_runtime_rejects_bare_strings_for_orm_enums() -> None:
    b_od: Any = "cascade"
    b_cm: Any = "drop"
    b_df: Any = "deferred"
    b_gn: Any = "stored"
    b_pt: Any = "range"
    b_jn: Any = "left"
    b_pl: Any = "direct"
    b_lk: Any = "update"
    b_sr: Any = "depth"
    b_un: Any = "rows"
    na = pgd.enums.OnDelete.NO_ACTION
    for match, fn in (
        ("OnDelete", lambda: pgd.fk(Region, on_delete=b_od)),
        ("OnDelete", lambda: pgd.self_fk(on_delete=b_od)),
        ("OnDelete", lambda: pgd.ForeignKey((Region.code,), (Region.region_id,), on_delete=b_od)),
        (
            "OnCommit",
            lambda: type(
                "BadTemp", (pgd.Table,), {"__annotations__": {"code": pgd.Col[str]}}, temp=b_cm
            ),
        ),
        (
            "OnCommit",
            lambda: type(
                "BadTempBool", (pgd.Table,), {"__annotations__": {"code": pgd.Col[str]}}, temp=True
            ),
        ),
        ("DeferMode", lambda: pgd.fk(Region, on_delete=na, defer=b_df)),
        ("DeferMode", lambda: pgd.self_fk(on_delete=na, defer=b_df)),
        (
            "DeferMode",
            lambda: pgd.ForeignKey((Region.code,), (Region.region_id,), on_delete=na, defer=b_df),
        ),
        ("GeneratedMode", lambda: pgd.generated(mode=b_gn)),
        ("PartitionStrategy", lambda: pgd.PartitionBy(strategy=b_pt, columns=("code",))),
        ("JoinKind", lambda: pgd.select(Region).join(Region, kind=b_jn)),
        (
            "LateralJoinKind",
            lambda: pgd.select(Region).join_lateral(
                pgd.lateral(pgd.select(Region), alias="lat"), kind=b_jn
            ),
        ),
        ("PoolMode", lambda: compile_stage_batch(StageGuestFeed, [], pool_mode=b_pl)),
        (
            "RowLockMode",
            lambda: (
                pgd.insert(Region)
                .values(Region(code="a", name="A"))
                .on_conflict_do_select(Region.code, for_lock=b_lk)
            ),
        ),
        ("SearchOrder", lambda: pgd.SearchClause(order=b_sr, by=("code",), set_col="ord")),
        ("FrameUnits", lambda: pgt.WindowFrame(units=b_un)),
    ):
        with pytest.raises(TypeError, match=match):
            fn()
    valid_cte = pgd.recursive_cte(
        "r",
        pgd.select(Region),
        lambda _ref: pgd.select(Region),
        search=pgd.SearchClause(order=pgd.enums.SearchOrder.DEPTH, by=("code",), set_col="ord"),
    )
    assert valid_cte.search == pgd.SearchClause(
        order=pgd.enums.SearchOrder.DEPTH, by=("code",), set_col="ord"
    )


@pytest.mark.unit
def test_runtime_rejects_bare_strings_for_migrate_enums() -> None:
    bad_ck: Any = "fk"
    with pytest.raises(TypeError, match="ConstraintKind"):
        pgdm.DropConstraint(table="t", name="c", constraint_kind=bad_ck)

    snap = pgdm.snapshot_from_tables(Region, schema="core")
    assert isinstance(snap.tables["region"].column_map(), frozendict)


@pytest.mark.unit
def test_pg_infinity_ordering_and_exports() -> None:
    pos = pgd.enums.PgInfinity.POSITIVE
    neg = pgd.enums.PgInfinity.NEGATIVE
    assert pos is pgd.enums.PgInfinity.POSITIVE
    assert neg is pgd.enums.PgInfinity.NEGATIVE
    assert pos is pgt.PgInfinity.POSITIVE
    assert str(pos) == "infinity"
    assert str(neg) == "-infinity"

    d = date(2026, 6, 15)
    dt = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)

    # PgInfinity vs PgInfinity
    pos2 = pgd.enums.PgInfinity("infinity")
    neg2 = pgd.enums.PgInfinity("-infinity")
    assert neg < pos
    assert neg <= pos
    assert neg <= neg2
    assert pos <= pos2
    assert not (pos < neg)
    assert not (pos < pos2)
    assert not (pos <= neg)
    assert pos > neg
    assert pos >= neg
    assert pos >= pos2
    assert neg >= neg2
    assert not (neg > pos)
    assert not (neg > neg2)
    assert not (neg >= pos)

    # PgInfinity vs date & datetime (both directions)
    for finite in (d, dt):
        assert neg < finite
        assert neg <= finite
        assert finite > neg
        assert finite >= neg
        assert finite < pos
        assert finite <= pos
        assert pos > finite
        assert pos >= finite
        assert not (pos < finite)
        assert not (pos <= finite)
        assert not (neg > finite)
        assert not (neg >= finite)

    # Unrelated types raise TypeError via NotImplemented
    for op in (
        lambda: pos < 1,
        lambda: pos <= 1,
        lambda: pos > 1,
        lambda: pos >= 1,
    ):
        with pytest.raises(TypeError):
            op()
