"""Unit tests for strict `pg.enums.*` StrEnum static & runtime enforcement."""

from datetime import UTC, date, datetime
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from pgdorm.query import compile_copy_from, compile_stage_batch
from tests.test_support.dorm import Region, StageGuestFeed


@pytest.mark.unit
def test_runtime_rejects_bare_strings_for_orm_enums() -> None:
    bad: Any = "cascade"
    with pytest.raises(TypeError, match="OnDelete"):
        pg.fk(Region, on_delete=bad)
    with pytest.raises(TypeError, match="OnDelete"):
        pg.self_fk(on_delete=bad)
    with pytest.raises(TypeError, match="OnDelete"):
        pg.ForeignKey((Region.code,), (Region.region_id,), on_delete=bad)

    bad_commit: Any = "drop"
    with pytest.raises(TypeError, match="OnCommit"):

        class BadTemp(pg.Table, temp=True, on_commit=bad_commit):
            code: pg.Col[str]

    bad_gen: Any = "stored"
    with pytest.raises(TypeError, match="GeneratedMode"):
        pg.generated(mode=bad_gen)

    bad_part: Any = "range"
    with pytest.raises(TypeError, match="PartitionStrategy"):
        pg.PartitionBy(strategy=bad_part, columns=("code",))

    bad_join: Any = "left"
    with pytest.raises(TypeError, match="JoinKind"):
        pg.select(Region).join(Region, kind=bad_join)
    with pytest.raises(TypeError, match="LateralJoinKind"):
        pg.select(Region).join_lateral(pg.lateral(pg.select(Region), alias="lat"), kind=bad_join)

    bad_copy: Any = "ignore"
    with pytest.raises(TypeError, match="CopyOnError"):
        compile_copy_from(Region, on_error=bad_copy)

    bad_pool: Any = "direct"
    with pytest.raises(TypeError, match="PoolMode"):
        compile_stage_batch(StageGuestFeed, [], pool_mode=bad_pool)

    bad_lock: Any = "update"
    with pytest.raises(TypeError, match="RowLockMode"):
        pg.insert(Region).values(Region(code="a", name="A")).on_conflict_do_select(
            Region.code, for_lock=bad_lock
        )

    bad_search: Any = "depth"
    with pytest.raises(TypeError, match="SearchOrder"):
        pg.recursive_cte(
            "r",
            pg.select(Region),
            lambda _ref: pg.select(Region),
            search=(bad_search, ["code"], "ord"),
        )

    valid_cte = pg.recursive_cte(
        "r",
        pg.select(Region),
        lambda _ref: pg.select(Region),
        search=(pg.enums.SearchOrder.DEPTH, ["code"], "ord"),
    )
    assert valid_cte.search == (pg.enums.SearchOrder.DEPTH, ("code",), "ord")

    bad_units: Any = "rows"
    with pytest.raises(TypeError, match="FrameUnits"):
        pgt.WindowFrame(units=bad_units)


@pytest.mark.unit
def test_runtime_rejects_bare_strings_for_migrate_enums() -> None:
    bad_scope: Any = "all_tables"
    with pytest.raises(TypeError, match="GrantScope"):
        pgm.GrantSchema(schema="public", role="app", scope=bad_scope)

    bad_ck: Any = "fk"
    with pytest.raises(TypeError, match="ConstraintKind"):
        pgm.DropConstraint(table="t", name="c", constraint_kind=bad_ck)

    bad_pk: Any = "rename"
    with pytest.raises(TypeError, match="PkStrategy"):
        pgm.TableMapping(target="t", pk_strategy=bad_pk)

    bad_surr: Any = "uuidv7"
    with pytest.raises(TypeError, match="SurrogatePkType"):
        pgm.TableMapping(target="t", surrogate_pk=bad_surr)

    snap = pgm.snapshot_from_tables(Region, schema="core")
    assert isinstance(snap.tables["region"].column_map(), frozendict)

    bad_mode: Any = "bind"
    with pytest.raises(TypeError, match="ScaffoldMode"):
        pgm.suggest_adoption_map(snap, mode=bad_mode)
    with pytest.raises(TypeError, match="ScaffoldMode"):
        pgm.scaffold_models(snap, mode=bad_mode)


@pytest.mark.unit
def test_pg_infinity_ordering_and_exports() -> None:
    pos = pg.PgInfinity.POSITIVE
    neg = pg.PgInfinity.NEGATIVE
    assert pos is pg.enums.PgInfinity.POSITIVE
    assert neg is pg.enums.PgInfinity.NEGATIVE
    assert pos is pgt.PgInfinity.POSITIVE
    assert str(pos) == "infinity"
    assert str(neg) == "-infinity"

    d = date(2026, 6, 15)
    dt = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)

    # PgInfinity vs PgInfinity
    pos2 = pg.PgInfinity("infinity")
    neg2 = pg.PgInfinity("-infinity")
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
