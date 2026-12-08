import pytest

import pgdorm as pg
from pgdorm import Col, MaterializedView, SchemaLintError, UnsafeDmlError, View
from pgdorm import typing as pgt
from pgdorm.view import (
    compile_create_view,
    compile_drop_view,
    compile_refresh_materialized_view,
)
from tests.test_support.dorm import (
    Booking,
    Code,
    Dormitory,
    DormitoryHeadcount,
    DormitoryRevenue,
    Guest,
    Region,
)

pytestmark = pytest.mark.unit


def test_dormitory_view_and_matview_metadata_and_ddl() -> None:
    assert DormitoryHeadcount.__pg_schema__ == "desk"
    assert DormitoryHeadcount.__pg_table__ == "dormitory_headcount"
    assert DormitoryHeadcount.__pg_is_view__ is True
    assert DormitoryHeadcount.__pg_is_materialized_view__ is False
    assert DormitoryHeadcount.__pg_read_only__ is True
    assert DormitoryHeadcount.__pg_column_order__ == ("dormitory_id", "booking_count")

    view_ddls = compile_create_view(DormitoryHeadcount)
    assert len(view_ddls) == 2
    assert view_ddls[0].sql.startswith("CREATE OR REPLACE VIEW desk.dormitory_headcount AS\nSELECT")
    assert view_ddls[1].sql == (
        "COMMENT ON VIEW desk.dormitory_headcount IS 'Active booking headcount per dormitory.'"
    )
    assert (
        compile_drop_view(DormitoryHeadcount, cascade=True).sql
        == "DROP VIEW IF EXISTS desk.dormitory_headcount CASCADE"
    )

    assert DormitoryRevenue.__pg_is_materialized_view__ is True
    assert DormitoryRevenue.__pg_with_data__ is True
    assert DormitoryRevenue.__pg_read_only__ is True
    mat_ddls = compile_create_view(DormitoryRevenue, if_not_exists=True)
    assert len(mat_ddls) == 3
    assert mat_ddls[0].sql.startswith(
        "CREATE MATERIALIZED VIEW IF NOT EXISTS desk.dormitory_revenue AS\nSELECT"
    )
    assert mat_ddls[0].sql.endswith("\nWITH DATA")
    assert "CREATE UNIQUE INDEX" in mat_ddls[1].sql
    assert mat_ddls[2].sql == (
        "COMMENT ON MATERIALIZED VIEW desk.dormitory_revenue "
        "IS 'Materialized payment revenue rollup per dormitory.'"
    )
    assert (
        compile_drop_view(DormitoryRevenue).sql
        == "DROP MATERIALIZED VIEW IF EXISTS desk.dormitory_revenue"
    )
    assert (
        compile_refresh_materialized_view(DormitoryRevenue, concurrently=True).sql
        == "REFRESH MATERIALIZED VIEW CONCURRENTLY desk.dormitory_revenue"
    )
    assert (
        compile_refresh_materialized_view(DormitoryRevenue, concurrently=False, with_data=False).sql
        == "REFRESH MATERIALIZED VIEW desk.dormitory_revenue WITH NO DATA"
    )


def test_read_only_view_rejects_dml_and_updatable_allows() -> None:
    with pytest.raises(UnsafeDmlError):
        pg.delete(DormitoryHeadcount).where(DormitoryHeadcount.dormitory_id == 1)

    with pytest.raises(UnsafeDmlError):
        pg.delete(DormitoryRevenue).where(DormitoryRevenue.dormitory_id == 1)

    class UpdatableDormView(View, schema="core", updatable=True):
        dormitory_id: Col[int]
        name: Col[str]

        @classmethod
        def __query__(cls) -> pgt.Select[object]:
            return pg.select(Dormitory).columns(Dormitory.dormitory_id, Dormitory.name)

    assert UpdatableDormView.__pg_read_only__ is False
    assert UpdatableDormView.__pg_updatable__ is True
    dml = pg.compile(pg.delete(UpdatableDormView).where(UpdatableDormView.dormitory_id == 1))
    assert "DELETE FROM core.updatable_dorm_view" in dml.sql
    ddls = compile_create_view(UpdatableDormView, or_replace=False)
    assert len(ddls) == 1
    assert ddls[0].sql.startswith("CREATE VIEW core.updatable_dorm_view AS\n")


def test_abstract_view_schema_inheritance_and_all_table_cols_and_left_join() -> None:
    class BaseNoSchemaView(View, abstract=True):
        pass

    class AbstractFrontDeskView(BaseNoSchemaView, schema="desk", abstract=True):
        pass

    class NestedAbstractView(AbstractFrontDeskView, abstract=True):
        pass

    class AbstractMatView(MaterializedView, schema="desk", abstract=True):
        pass

    class RegionMirror(NestedAbstractView):
        region_id: Col[int]
        code: Col[Code]
        name: Col[str]
        parent_region_id: Col[int | None]

        @classmethod
        def __query__(cls) -> pgt.Select[object]:
            return pg.select(Region)

    assert RegionMirror.__pg_schema__ == "desk"
    assert AbstractMatView.__pg_is_materialized_view__ is True

    class GuestBookingSummary(NestedAbstractView):
        _helper_const: int = 1
        guest_id: Col[int]
        booking_id: Col[int | None]

        @classmethod
        def __query__(cls) -> pgt.Select[object]:
            return (
                pg.select(Guest)
                .join(Booking, kind=pg.enums.JoinKind.LEFT, via=Booking.primary_guest_id)
                .columns(Guest.guest_id, Booking.booking_id)
            )

    assert GuestBookingSummary.__pg_schema__ == "desk"
    assert GuestBookingSummary.__pg_columns__["booking_id"].nullable is True

    class GuestLateralView(NestedAbstractView):
        guest_id: Col[int]

        @classmethod
        def __query__(cls) -> pgt.Select[object]:
            lat = pg.lateral(
                pg.select(Booking)
                .where(Booking.primary_guest_id == Guest.guest_id)
                .columns(Booking.booking_id)
                .limit(1),
                alias="latest_booking",
            )
            return pg.select(Guest).join_lateral(lat).columns(Guest.guest_id)

    assert GuestLateralView.__pg_table__ == "guest_lateral_view"


def test_materialized_view_with_no_data_and_concurrent_refresh_lint() -> None:
    class UnindexedMatView(MaterializedView, schema="desk", with_data=False):
        dormitory_id: Col[int]

        @classmethod
        def __query__(cls) -> pgt.Select[object]:
            return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    ddls = compile_create_view(UnindexedMatView)
    assert len(ddls) == 1
    assert ddls[0].sql.endswith("\nWITH NO DATA")

    with pytest.raises(SchemaLintError, match="unique=True"):
        compile_refresh_materialized_view(UnindexedMatView, concurrently=True)

    with pytest.raises(SchemaLintError, match="MaterializedView subclass"):
        compile_refresh_materialized_view(DormitoryHeadcount)  # ty: ignore[invalid-argument-type]


def test_view_schema_and_definition_lint_errors() -> None:
    with pytest.raises(SchemaLintError, match="explicit `name=` overrides are forbidden"):

        class BadNamedView(View, schema="desk", name="custom"):
            dormitory_id: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    with pytest.raises(SchemaLintError, match="explicit `schema="):

        class MissingSchemaView(View):
            dormitory_id: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    with pytest.raises(SchemaLintError, match="_pgdorm"):

        class ReservedSchemaView(View, schema="_pgdorm"):
            dormitory_id: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    with pytest.raises(SchemaLintError, match="at least one Col"):

        class EmptyView(View, schema="desk"):
            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    with pytest.raises(NotImplementedError, match="__query__"):

        class NoQueryView(View, schema="desk"):
            dormitory_id: Col[int]

    with pytest.raises(SchemaLintError, match=r"must return a pg\.Select"):

        class BadQueryTypeView(View, schema="desk"):
            dormitory_id: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return "not a select"  # ty: ignore[invalid-explicit-return]

    with pytest.raises(SchemaLintError, match="always read-only"):

        class UpdatableMatView(MaterializedView, schema="desk", updatable=True):
            dormitory_id: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    with pytest.raises(SchemaLintError, match=r"only pg\.Index constraints"):

        class BadConstraintMatView(MaterializedView, schema="desk"):
            dormitory_id: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(cls.dormitory_id),)


def test_view_projection_lint_errors() -> None:
    with pytest.raises(SchemaLintError, match="do not match __query__"):

        class WrongNameView(View, schema="desk"):
            wrong_col: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    with pytest.raises(SchemaLintError, match="declared type"):

        class WrongTypeView(View, schema="desk"):
            dormitory_id: Col[str]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    with pytest.raises(SchemaLintError, match="declared nullable"):

        class WrongNullabilityView(View, schema="desk"):
            dormitory_id: Col[int | None]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Dormitory).columns(Dormitory.dormitory_id)

    with pytest.raises(SchemaLintError, match="has no column name"):

        class UnlabeledExprView(View, schema="desk"):
            total: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select(Booking).columns(pg.count(Booking.booking_id))

    with pytest.raises(SchemaLintError, match="must project explicit columns"):

        class ScalarAllColsView(View, schema="desk"):
            val: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return pg.select_expr(pg.lit(1).alias("val"))._retype(
                    projection=pg.query.AllTableCols()
                )

    with pytest.raises(SchemaLintError, match="nullable"):

        class RightJoinBadView(View, schema="core"):
            dormitory_id: Col[int]
            region_id: Col[int]

            @classmethod
            def __query__(cls) -> pgt.Select[object]:
                return (
                    pg.select(Dormitory)
                    .join(Region, kind=pg.enums.JoinKind.RIGHT)
                    .columns(Dormitory.dormitory_id, Region.region_id)
                )
