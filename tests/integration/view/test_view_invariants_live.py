"""Declarative View and MaterializedView linting and DDL invariants."""

import pytest

import pgdorm as pg
import pgdorm.typing as pgt
from pgdorm.enums import JoinKind
from pgdorm.testing import TestDB
from tests.test_support.dorm import Code, Dormitory, Region

pytestmark = pytest.mark.integration


@pytest.mark.xfail(
    strict=True,
    reason=(
        "View projection linter marks only joined targets nullable on LEFT/FULL joins "
        "and misses the nullable left source on RIGHT/FULL joins, hydrating None into Col[int]"
    ),
)
async def test_view_linter_requires_nullable_left_columns_on_right_and_full_joins(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region, Dormitory)

    async def _define_and_query() -> None:
        class RightJoinDormView(pg.View, schema="core"):
            dormitory_id: pg.Col[int]
            region_id: pg.Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return (
                    pg.select(Dormitory)
                    .join(Region, kind=JoinKind.RIGHT)
                    .columns(Dormitory.dormitory_id, Region.region_id)
                )

        await pg_db.create_all(RightJoinDormView)
        await pg_db.insert(Region(code="EMPTY", name="No Dorms"))
        rows = await pg_db.all(pg.select(RightJoinDormView))
        assert all(row.dormitory_id is not None for row in rows)

    with pytest.raises(pg.SchemaLintError, match="nullable"):
        await _define_and_query()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "compile_create_view compiles __query__() with bind placeholders ($1) and drops "
        "params, emitting invalid CREATE VIEW DDL rejected by PostgreSQL with 42P02"
    ),
)
async def test_view_with_filter_literal_executes_without_unbound_param(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    await pg_db.insert(Region(code="EU", name="Europe"))
    await pg_db.insert(Region(code="NA", name="North America"))

    class EuropeRegionView(pg.View, schema="core"):
        region_id: pg.Col[int]
        code: pg.Col[Code]

        @classmethod
        def __query__(cls) -> pgt.Select[object]:
            return (
                pg.select(Region).columns(Region.region_id, Region.code).where(Region.code == "EU")
            )

    await pg_db.create_all(EuropeRegionView)
    rows = await pg_db.all(pg.select(EuropeRegionView))
    assert [row.code for row in rows] == ["EU"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "validate_refresh_concurrently accepts expression-based UNIQUE indexes that "
        "PostgreSQL rejects on REFRESH MATERIALIZED VIEW CONCURRENTLY with 55000"
    ),
)
async def test_materialized_view_concurrent_refresh_rejects_expression_unique_index(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)
    await pg_db.insert(Region(code="EU", name="Europe"))

    class LowerCodeMatView(pg.MaterializedView, schema="core"):
        region_id: pg.Col[int]
        code: pg.Col[Code]

        @classmethod
        def __query__(cls) -> pgt.Select[object]:
            return pg.select(Region).columns(Region.region_id, Region.code)

        @classmethod
        def __constraints__(cls) -> tuple[pg.Index, ...]:
            return (pg.Index(pg.func("lower", cls.code), unique=True),)

    await pg_db.create_all(LowerCodeMatView)

    with pytest.raises(pg.SchemaLintError, match="concurrent"):
        await pg_db.refresh(LowerCodeMatView, concurrently=True)
