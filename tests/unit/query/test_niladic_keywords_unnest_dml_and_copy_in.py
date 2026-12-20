"""Unit tests for niladic SQL session keywords, UNNEST in DML FROM/USING, and copy_in prep."""

from dataclasses import dataclass
from datetime import datetime

import pytest

import pgdorm as pg
from pgdorm.query import (
    current_catalog,
    current_role,
    current_schema,
    current_user,
    prepare_copy_in,
    resolve_partition_target,
    session_user,
)
from pgdorm.runtime import ReadPool, ReadTransaction, ScopedReadPool
from tests.test_support.dorm import (
    READ_ONLY_TABLES,
    Guest,
    Room,
    SecurityDeskLog,
    Species,
    SpeciesType,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestFeedDto:
    email: str
    first_name: str
    last_name: str
    scratch: str = "drop"


class AllDefaultRow(pg.Table, schema="ops"):
    all_default_row_id: pg.Col[int] = pg.pk()
    created_at: pg.Col[datetime] = pg.created_at()


class TempDeleteRowsCopy(pg.Table, temp=pg.enums.OnCommit.DELETE_ROWS):
    label: pg.Col[str] = pg.col()


def test_niladic_sql_keywords_emit_parentheseless_sql_and_func_lint_hint() -> None:
    stmt = pg.select_expr(
        current_user(),
        session_user(),
        current_role(),
        current_schema(),
        current_catalog(),
    )
    compiled = pg.compile(stmt)
    assert compiled.sql == (
        "SELECT CURRENT_USER, SESSION_USER, CURRENT_ROLE, CURRENT_SCHEMA, CURRENT_CATALOG"
    )
    assert "()" not in compiled.sql

    # Probeable static coverage with 0 unprobeable queries and 3VL nullability on current_schema.
    cov_sel = pg.inspect_coverage(stmt)
    assert cov_sel.is_probeable is True
    assert cov_sel.unprobeable_reason is None

    cov_schema = pg.inspect_coverage(pg.select(Guest).where(current_schema() == pg.lit("desk")))
    assert cov_schema.is_probeable is True
    assert {b.outcome for b in cov_schema.branches} >= {"true", "false"}

    # pg.func(...) rejects all 5 niladic SQL keywords with an actionable SchemaLintError.
    for kw in (
        "current_user",
        "session_user",
        "current_role",
        "current_schema",
        "current_catalog",
    ):
        with pytest.raises(pg.SchemaLintError, match=rf"use pg\.{kw}\(\) instead"):
            pg.func(kw)
        with pytest.raises(pg.SchemaLintError, match=rf"use pg\.{kw}\(\) instead"):
            pg.func(f"pg_catalog.{kw.upper()}")


def test_update_from_and_delete_using_accept_unnest_source() -> None:
    u_upd = pg.unnest(gid=[1, 2], pts=[50, 90]).as_("u")
    upd = (
        pg.update(Guest)
        .set(peanut_points=u_upd.pts)
        .from_(u_upd)
        .where(Guest.guest_id == u_upd.gid)
        .returning(Guest.guest_id, Guest.peanut_points, u_upd.pts)
    )
    upd_compiled = pg.compile(upd)
    assert "FROM unnest($1, $2) WITH ORDINALITY AS u(gid, pts, ord)" in upd_compiled.sql
    assert upd_compiled.param_types == ("BIGINT[]", "BIGINT[]")
    assert "SET peanut_points = u.pts" in upd_compiled.sql
    assert "WHERE guest.guest_id = u.gid" in upd_compiled.sql
    assert "RETURNING guest.guest_id, guest.peanut_points, u.pts" in upd_compiled.sql
    assert pg.inspect_coverage(upd).is_probeable is True

    assert resolve_partition_target("ops.part_a", "fallback") == ("ops", "part_a")
    assert resolve_partition_target("part_b", "fallback") == ("fallback", "part_b")
    assert resolve_partition_target(Room, "fallback") == ("ops", "room")

    u_del = pg.unnest(email=["a@savanna.org", "b@savanna.org"]).as_("d")
    del_stmt = (
        pg.delete(Guest).using(u_del).where(Guest.email == u_del.email).returning(Guest.guest_id)
    )
    del_compiled = pg.compile(del_stmt)
    assert "USING unnest($1) WITH ORDINALITY AS d(email, ord)" in del_compiled.sql
    assert del_compiled.param_types == ("TEXT[]",)
    assert "WHERE guest.email = d.email" in del_compiled.sql
    assert pg.inspect_coverage(del_stmt).is_probeable is True

    # Mixing UnnestSource + Table + CTE in Update.from_ compiles cleanly.
    room_cte = pg.cte("active_rooms", pg.select(Room).columns(Room.room_id))
    mixed = (
        pg.update(Guest)
        .set(peanut_points=u_upd.pts)
        .from_(u_upd, room_cte, Room)
        .where((Guest.guest_id == u_upd.gid) & (Room.room_id == room_cte[Room.room_id]))
    )
    mixed_sql = pg.compile(mixed).sql
    assert "WITH active_rooms" in mixed_sql
    assert "FROM unnest(" in mixed_sql
    assert "active_rooms" in mixed_sql
    assert "ops.room" in mixed_sql

    with pytest.raises(pg.QueryBuildError, match="requires at least one source"):
        pg.update(Guest).from_()
    with pytest.raises(pg.QueryBuildError, match="requires at least one source"):
        pg.delete(Guest).using()


def test_prepare_copy_in_validation_extraction_and_read_only_surface() -> None:
    # Read-only surfaces must not expose copy_in.
    assert not hasattr(ReadPool, "copy_in")
    assert not hasattr(ReadTransaction, "copy_in")
    assert not hasattr(ScopedReadPool, "copy_in")

    # Empty rows returns None after validating target writability and exclude flags.
    assert prepare_copy_in(Guest, []) is None
    with pytest.raises(pg.UnsafeDmlError, match="read_only=True"):
        prepare_copy_in(READ_ONLY_TABLES[0], [])
    with pytest.raises(pg.QueryBuildError, match="abstract"):
        prepare_copy_in(SecurityDeskLog, [])
    with pytest.raises(pg.UnsafeDmlError, match="TypeTable"):
        prepare_copy_in(SpeciesType, [])  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        prepare_copy_in(Guest, [], exclude=("country",))
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        prepare_copy_in(Guest, [], by_name=True, exclude="country")

    # Table instances extract non-generated populated columns and apply TypeDecorators.
    payload = prepare_copy_in(
        Guest,
        [
            Guest(email="  A@SAVANNA.ORG ", first_name="Ada", last_name="One", peanut_points=10),
            Guest(email="B@SAVANNA.ORG", first_name="Bea", last_name="Two", peanut_points=20),
        ],
    )
    assert payload is not None
    assert payload.schema == "desk"
    assert payload.table == "guest"
    assert "email" in payload.columns
    assert "full_name" not in payload.columns  # generated column excluded
    assert "guest_id" not in payload.columns  # omitted PK default excluded
    email_idx = payload.columns.index("email")
    assert payload.column_arrays[email_idx] == ["a@savanna.org", "b@savanna.org"]

    # by_name=True DTO extraction with exclude + temp table schema resolution ("pg_temp").
    dto_payload = prepare_copy_in(
        Guest,
        [_GuestFeedDto(email="C@SAVANNA.ORG", first_name="Cee", last_name="Three")],
        by_name=True,
        exclude=("scratch",),
    )
    assert dto_payload is not None
    assert "scratch" not in dto_payload.columns
    assert dto_payload.column_arrays[dto_payload.columns.index("email")] == ["c@savanna.org"]

    temp_payload = prepare_copy_in(
        StageGuestFeed,
        [
            StageGuestFeed(
                email="t@savanna.org",
                first_name="Temp",
                last_name="Row",
                species_type_id=Species.SAVANNA,
            )
        ],
    )
    assert temp_payload is not None
    assert temp_payload.schema == "pg_temp"

    # PoolMode.TRANSACTION forbids temp=OnCommit.DELETE_ROWS on copy_in while allowing DROP.
    assert (
        prepare_copy_in(
            StageGuestFeed,
            [],
            pool_mode=pg.enums.PoolMode.TRANSACTION,
        )
        is None
    )
    assert (
        prepare_copy_in(
            TempDeleteRowsCopy,
            [TempDeleteRowsCopy(label="ok")],
            pool_mode=pg.enums.PoolMode.DIRECT,
        )
        is not None
    )
    with pytest.raises(pg.QueryBuildError, match=r"OnCommit\.DROP"):
        prepare_copy_in(
            TempDeleteRowsCopy,
            [TempDeleteRowsCopy(label="blocked")],
            pool_mode=pg.enums.PoolMode.TRANSACTION,
        )

    # Mixed omitted server-default values across rows fail fast instead of silently writing NULL.
    with pytest.raises(pg.QueryBuildError, match="cannot mix omitted server-default"):
        prepare_copy_in(
            Guest,
            [
                Guest(email="m1@savanna.org", first_name="M1", last_name="One"),
                Guest(
                    guest_id=10,
                    email="m2@savanna.org",
                    first_name="M2",
                    last_name="Two",
                ),
            ],
        )

    # All-default rows with zero populated columns fail fast.
    with pytest.raises(pg.QueryBuildError, match="requires at least one populated column"):
        prepare_copy_in(AllDefaultRow, [AllDefaultRow()], by_name=False)
