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
def test_runtime_rejects_bare_strings_for_orm_enums() -> None:
    bad: Any = "cascade"
    with pytest.raises(TypeError, match="OnDelete"):
        pgd.fk(Region, on_delete=bad)
    with pytest.raises(TypeError, match="OnDelete"):
        pgd.self_fk(on_delete=bad)
    with pytest.raises(TypeError, match="OnDelete"):
        pgd.ForeignKey((Region.code,), (Region.region_id,), on_delete=bad)

    bad_commit: Any = "drop"
    with pytest.raises(TypeError, match="OnCommit"):

        class BadTemp(pgd.Table, temp=bad_commit):
            code: pgd.Col[str]

    with pytest.raises(TypeError, match="OnCommit"):

        class BadTempBool(pgd.Table, temp=True):  # ty: ignore[invalid-argument-type]
            code: pgd.Col[str]

    bad_defer: Any = "deferred"
    with pytest.raises(TypeError, match="DeferMode"):
        pgd.fk(Region, on_delete=pgd.enums.OnDelete.NO_ACTION, defer=bad_defer)
    with pytest.raises(TypeError, match="DeferMode"):
        pgd.self_fk(on_delete=pgd.enums.OnDelete.NO_ACTION, defer=bad_defer)
    with pytest.raises(TypeError, match="DeferMode"):
        pgd.ForeignKey(
            (Region.code,),
            (Region.region_id,),
            on_delete=pgd.enums.OnDelete.NO_ACTION,
            defer=bad_defer,
        )

    bad_gen: Any = "stored"
    with pytest.raises(TypeError, match="GeneratedMode"):
        pgd.generated(mode=bad_gen)

    bad_part: Any = "range"
    with pytest.raises(TypeError, match="PartitionStrategy"):
        pgd.PartitionBy(strategy=bad_part, columns=("code",))

    bad_join: Any = "left"
    with pytest.raises(TypeError, match="JoinKind"):
        pgd.select(Region).join(Region, kind=bad_join)
    with pytest.raises(TypeError, match="LateralJoinKind"):
        pgd.select(Region).join_lateral(pgd.lateral(pgd.select(Region), alias="lat"), kind=bad_join)

    bad_pool: Any = "direct"
    with pytest.raises(TypeError, match="PoolMode"):
        compile_stage_batch(StageGuestFeed, [], pool_mode=bad_pool)

    bad_lock: Any = "update"
    with pytest.raises(TypeError, match="RowLockMode"):
        pgd.insert(Region).values(Region(code="a", name="A")).on_conflict_do_select(
            Region.code, for_lock=bad_lock
        )

    bad_search: Any = "depth"
    with pytest.raises(TypeError, match="SearchOrder"):
        pgd.SearchClause(order=bad_search, by=("code",), set_col="ord")

    valid_cte = pgd.recursive_cte(
        "r",
        pgd.select(Region),
        lambda _ref: pgd.select(Region),
        search=pgd.SearchClause(order=pgd.enums.SearchOrder.DEPTH, by=("code",), set_col="ord"),
    )
    assert valid_cte.search == pgd.SearchClause(
        order=pgd.enums.SearchOrder.DEPTH, by=("code",), set_col="ord"
    )

    bad_units: Any = "rows"
    with pytest.raises(TypeError, match="FrameUnits"):
        pgt.WindowFrame(units=bad_units)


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
