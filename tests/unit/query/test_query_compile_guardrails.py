from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

import pgdorm as pgd
from tests.test_support.dorm import (
    Booking,
    CardPayment,
    DoorEvent,
    Dormitory,
    Guest,
    GuestReviewArchive,
    Region,
    Room,
    RoomAssignment,
    SecurityShift,
    Task,
)
from tests.test_support.external_fk_fixtures import (
    AuthUser,
    ExternalOrder,
    ExternalOrderMirror,
    LegacyCustomer,
)
from tests.unit.query.test_query_compile import _CTE_REGION, _REG_ALIAS

_CAST_EXPR = Region.name.cast(str)
_BAD_DELETE: Any = pgd.delete(Region).where(Region.region_id == 1)
_WRONG_PATCH: Any = pgd.Patch(Dormitory, name="x")
_BAD_CTE_AS_TBL: Any = _CTE_REGION
_BAD_TBL_AS_CTE: Any = Region


@pytest.mark.parametrize(
    ("action", "exc_cls", "match"),
    [
        pytest.param(lambda: _CAST_EXPR == None, TypeError, "is_null", id="eq-none"),  # noqa: E711 — tests TypeError guardrail on == None
        pytest.param(lambda: _CAST_EXPR != None, TypeError, "is_not_null", id="ne-none"),  # noqa: E711 — tests TypeError guardrail on != None
        pytest.param(
            lambda: _CAST_EXPR.filter(Region.name == "a"),
            TypeError,
            "aggregate",
            id="filter-non-agg",
        ),
        pytest.param(_CAST_EXPR.over, TypeError, "window", id="over-non-win"),
        pytest.param(
            lambda: _CAST_EXPR.asc(nulls_first=True, nulls_last=True),
            ValueError,
            "nulls_first",
            id="asc-nulls-conflict",
        ),
        pytest.param(
            lambda: _CAST_EXPR.desc(nulls_first=True, nulls_last=True),
            ValueError,
            "nulls_first",
            id="desc-nulls-conflict",
        ),
        pytest.param(
            lambda: pgd.tuple_(Region.region_id, Region.name) == (1,),
            ValueError,
            "arity mismatch",
            id="tuple-arity",
        ),
        pytest.param(
            lambda: pgd.cte("c", _BAD_DELETE),
            pgd.errors.QueryBuildError,
            "returning",
            id="write-cte-missing-returning",
        ),
        pytest.param(
            lambda: pgd.select(Region).for_update(nowait=True, skip_locked=True),
            ValueError,
            "nowait=True and skip_locked=True",
            id="lock-nowait-skip-locked",
        ),
        pytest.param(
            lambda: pgd.select(Region).allow_seq_scan(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-seq-scan-reason",
        ),
        pytest.param(
            lambda: pgd.delete(Region).allow_full_table(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-delete-reason",
        ),
        pytest.param(
            lambda: pgd.update(Region).allow_full_table(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-update-reason",
        ),
        pytest.param(
            lambda: pgd.compile(pgd.insert(Region)),
            ValueError,
            r"no \.values",
            id="insert-no-values",
        ),
        pytest.param(
            lambda: pgd.compile(pgd.insert(Region).values([])),
            ValueError,
            "at least 1 row",
            id="insert-many-empty",
        ),
        pytest.param(
            lambda: pgd.compile(pgd.update(Region).where(Region.region_id == 1)),
            ValueError,
            r"at least one \.set",
            id="update-no-set",
        ),
        pytest.param(
            lambda: pgd.update(Region).patch(_WRONG_PATCH),
            TypeError,
            "Cannot apply Patch",
            id="update-wrong-patch",
        ),
        pytest.param(
            lambda: pgd.compile(pgd.merge(Region)),
            ValueError,
            r"requires \.using",
            id="merge-no-using",
        ),
        pytest.param(
            lambda: pgd.compile(pgd.merge(Region).using(Dormitory)),
            ValueError,
            r"requires \.on",
            id="merge-no-on",
        ),
    ],
)
def test_expr_and_statement_guardrails(
    action: Callable[[], Any], exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        action()


@pytest.mark.parametrize(
    ("action", "exc_cls", "match"),
    [
        pytest.param(
            lambda: pgd.select(Dormitory).join(Region, via=(Dormitory.region_id, Region.region_id)),
            pgd.errors.JoinLintError,
            "single table",
            id="via-multi-table",
        ),
        pytest.param(
            lambda: pgd.select(Dormitory).join(Region, via=()),
            TypeError,
            "Col or non-empty sequence",
            id="via-empty-tuple",
        ),
        pytest.param(
            lambda: pgd.select(Dormitory).join(Region, via=Dormitory.name),
            pgd.errors.JoinLintError,
            "No foreign key matching",
            id="via-non-fk-col",
        ),
        pytest.param(
            lambda: pgd.select(Dormitory).join(_REG_ALIAS, via=Dormitory.name),
            pgd.errors.JoinLintError,
            "No foreign key matching",
            id="aliased-non-fk-rejected",
        ),
        pytest.param(
            lambda: pgd.select(Dormitory).join(
                _REG_ALIAS, via=Dormitory.region_id, require_using=True
            ),
            pgd.errors.JoinLintError,
            "cannot use USING",
            id="aliased-require-using",
        ),
        pytest.param(
            lambda: pgd.compile(pgd.select(Guest).join(GuestReviewArchive)),
            pgd.errors.JoinLintError,
            "unindexed FK",
            id="unindexed-fk-lint",
        ),
        pytest.param(
            lambda: pgd.select(Room).join(Dormitory).join(DoorEvent),
            pgd.errors.JoinLintError,
            r"ambiguous join.*door_event\(room_id\) -> room\(room_id\)",
            id="ambiguous-reverse-fk",
        ),
        pytest.param(
            lambda: pgd.select(Region).join(SecurityShift),
            pgd.errors.JoinLintError,
            "No foreign key relationship",
            id="unrelated-tables",
        ),
        pytest.param(
            lambda: pgd.select(Region).join(_BAD_CTE_AS_TBL),
            pgd.errors.QueryBuildError,
            "requires on=<predicate> or kind=JoinKind.CROSS",
            id="join-cte-requires-predicate",
        ),
        pytest.param(
            lambda: pgd.select(Region).join_cte(
                _BAD_TBL_AS_CTE, Region.region_id, Region.region_id
            ),
            TypeError,
            "Cte or CteRef",
            id="join-cte-rejects-table",
        ),
        pytest.param(
            lambda: pgd.select(Region).join_cte(
                _CTE_REGION, pgd.lit(1), _CTE_REGION[Region.region_id]
            ),
            TypeError,
            "Unsupported left join column",
            id="join-cte-bad-left",
        ),
        pytest.param(
            lambda: pgd.select(Region).join_cte(_CTE_REGION, Region.region_id, pgd.lit(1)),
            TypeError,
            "Unsupported right join column",
            id="join-cte-bad-right",
        ),
        pytest.param(
            lambda: pgd.select(_CTE_REGION).join(Region),
            TypeError,
            "Cannot join a Table",
            id="select-cte-join-table",
        ),
        pytest.param(
            lambda: pgd.compile(pgd.with_(_CTE_REGION, query=pgd.select(_CTE_REGION))),
            pgd.errors.QueryBuildError,
            r"requires \.columns\(",
            id="select-cte-requires-columns",
        ),
        pytest.param(
            lambda: pgd.select(Dormitory).join(Region, via=Region.region_id),
            pgd.errors.JoinLintError,
            r"expects the child FK column.*try omitting via= or passing via=dormitory\.region_id",
            id="via-parent-pk-hint",
        ),
    ],
)
def test_join_and_cte_guardrails(
    action: Callable[[], Any], exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        action()


def test_func_name_cannot_smuggle_raw_sql() -> None:
    for bad in ("now() --", "a.b.c", "1bad", "", "pg_sleep(1); SELECT 1", "a."):
        with pytest.raises(ValueError, match="Invalid SQL function name"):
            pgd.func(bad)


def test_fk_index_lint_checks_pk_unique_partial_and_column_unique(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pgdorm.model import ResolvedForeignKey

    # 1. Single-column unindexed FK on a table with a PK, Unique, and partial Index must fail lint:
    fk_unindexed_1col = ResolvedForeignKey(
        name="fk_room_number_guest",
        columns=("number",),
        ref_schema=Guest.__pg_schema__,
        ref_table=Guest.__pg_table__,
        ref_columns=("guest_id",),
        auto_index=False,
    )
    monkeypatch.setattr(Room, "__pg_resolved_fks__", (fk_unindexed_1col,))
    with pytest.raises(pgd.errors.JoinLintError, match="unindexed FK"):
        pgd.compile(pgd.select(Guest).join(Room))

    # 2. Exact-length Unique(dormitory_id, number) satisfies auto_index=False composite FK:
    fk_exact_unique = ResolvedForeignKey(
        name="fk_room_uq_guest",
        columns=("dormitory_id", "number"),
        ref_schema=Guest.__pg_schema__,
        ref_table=Guest.__pg_table__,
        ref_columns=("guest_id", "email"),
        auto_index=False,
    )
    monkeypatch.setattr(Room, "__pg_resolved_fks__", (fk_exact_unique,))
    assert "JOIN ops.room" in pgd.compile(pgd.select(Guest).join(Room)).sql

    # 3. Partial index (where_sql is not None) must NOT satisfy an unindexed FK:
    fk_partial_only = ResolvedForeignKey(
        name="fk_room_partial_guest",
        columns=("dormitory_id", "room_category_type_id"),
        ref_schema=Guest.__pg_schema__,
        ref_table=Guest.__pg_table__,
        ref_columns=("guest_id", "species_type_id"),
        auto_index=False,
    )
    monkeypatch.setattr(Room, "__pg_resolved_fks__", (fk_partial_only,))
    with pytest.raises(pgd.errors.JoinLintError, match="unindexed FK"):
        pgd.compile(pgd.select(Guest).join(Room))

    # 4. Composite FK starting with a 1-col unique=True column (Guest.email) is NOT fully indexed:
    fk_comp_with_unique_lead = ResolvedForeignKey(
        name="fk_guest_email_first_region",
        columns=("email", "first_name"),
        ref_schema=Region.__pg_schema__,
        ref_table=Region.__pg_table__,
        ref_columns=("code", "name"),
        auto_index=False,
    )
    monkeypatch.setattr(Guest, "__pg_resolved_fks__", (fk_comp_with_unique_lead,))
    with pytest.raises(pgd.errors.JoinLintError, match="unindexed FK"):
        pgd.compile(pgd.select(Region).join(Guest))


def test_multi_hop_using_collision_falls_back_to_on() -> None:
    # Room -> RoomAssignment via USING (room_id) coalesces room_id, so Task may also use USING.
    q_coalesced = pgd.select(Room).join(RoomAssignment).join(Task)
    sql_coalesced = pgd.compile(q_coalesced).sql
    assert "JOIN desk.room_assignment USING (room_id)" in sql_coalesced
    assert "JOIN ops.task USING (room_id)" in sql_coalesced

    # When Room -> RoomAssignment uses ON (not USING), room_id exists on both tables without
    # coalescing, so joining Task via USING would trigger PG 42702 and must fall back to ON.
    q_on = (
        pgd.select(Room).join(RoomAssignment, on=Room.room_id == RoomAssignment.room_id).join(Task)
    )
    sql_on = pgd.compile(q_on).sql
    assert "JOIN ops.task ON room.room_id = task.room_id" in sql_on

    with pytest.raises(pgd.errors.JoinLintError, match=r"JoinLint\(require_using=True\)"):
        (
            pgd.select(Room)
            .join(RoomAssignment, on=Room.room_id == RoomAssignment.room_id)
            .join(Task, require_using=True)
        )


def test_multi_arg_select_raises_guided_query_build_error() -> None:
    multi_select: Any = pgd.select
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"pg\.select\(Guest\)\.columns\(Guest\.email, Guest\.first_name\)",
    ):
        multi_select(Guest.email, Guest.first_name)

    with pytest.raises(pgd.errors.QueryBuildError, match=r"pg\.select_expr"):
        multi_select(Guest.email, pgd.func("upper", Guest.first_name))

    with pytest.raises(pgd.errors.QueryBuildError, match=r"pg\.select_expr"):
        multi_select(Guest, Booking)


def test_query_guardrails_sti_merge_and_subquery_ctes() -> None:
    # Merge with STI variant source filters the source relation cleanly.
    merge_sti = pgd.compile(
        pgd.merge(Booking)
        .using(CardPayment)
        .on((Booking.booking_id, CardPayment.booking_id))
        .when_matched_update(Booking.reference_code.to(pgd.lit("X")))
    )
    assert "USING (\nSELECT" in merge_sti.sql
    assert "payment_method_type_id" in merge_sti.sql

    # Explicit on= with require_using=True raises JoinLintError.
    with pytest.raises(pgd.errors.JoinLintError, match=r"require_using=True"):
        pgd.select(Room).join(
            Dormitory, on=Room.dormitory_id == Dormitory.dormitory_id, require_using=True
        )

    # Unbound read CTE inside EXISTS subquery is hoisted automatically.
    vip = pgd.cte("vip", pgd.select(Guest).columns(Guest.guest_id).where(Guest.peanut_points > 10))
    ex_sql = pgd.compile(
        pgd.select(Booking).where(
            pgd.exists(
                pgd.select(vip)
                .columns(vip[Guest.guest_id])
                .where(vip[Guest.guest_id] == Booking.primary_guest_id)
            )
        )
    ).sql
    assert ex_sql.startswith("WITH vip AS")
    assert "EXISTS" in ex_sql


def test_query_dx_hints_for_compile_attr_and_insert_bulk_rows() -> None:
    stmt: Any = pgd.select(Guest)
    with pytest.raises(AttributeError, match=r"Did you mean 'pg\.compile\(stmt\)'\?"):
        _ = stmt.compile

    upd_stmt: Any = pgd.update(Guest).set(first_name="A").where(Guest.guest_id == 1)
    with pytest.raises(AttributeError, match=r"Did you mean 'pg\.compile\(stmt\)'\?"):
        _ = upd_stmt.compile

    with pytest.raises(AttributeError, match="has no attribute 'no_such_method'"):
        _ = stmt.no_such_method

    g = Guest(first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    g2 = Guest(first_name="Amina", last_name="Osei", email="a@dorm.io")
    ins_list = pgd.insert(Guest).values([g, g2])
    assert isinstance(ins_list, pgd.query.InsertMany)
    assert "unnest(" in pgd.compile(ins_list).sql

    ins_tuple = pgd.insert(Guest).values((g,))
    assert isinstance(ins_tuple, pgd.query.InsertMany)
    assert "unnest(" in pgd.compile(ins_tuple).sql

    # Shorthand pgd.insert(rows) for Table and Create sequences
    ins_short = pgd.insert([g, g2])
    assert isinstance(ins_short, pgd.query.InsertMany)
    assert "unnest(" in pgd.compile(ins_short).sql
    ins_create_seq = pgd.insert(
        [pgd.Create(Guest, first_name="C", last_name="D", email="c@dorm.io")]
    )
    assert isinstance(ins_create_seq, pgd.query.InsertMany)
    assert "unnest(" in pgd.compile(ins_create_seq).sql

    # Preserve pre-attached tag / timeout / on_conflict_do_update(by_name=True) on .values(rows)
    ins_meta = (
        pgd.insert(Guest)
        .tag("bulk.guests")
        .timeout(2.5)
        .on_conflict_do_update(Guest.email, by_name=True)
        .values([{"email": "m@dorm.io", "first_name": "M", "last_name": "N"}], by_name=True)
    )
    assert ins_meta.op_tag == "bulk.guests"
    assert ins_meta.timeout_ms == 2500
    assert "ON CONFLICT (email) DO UPDATE SET" in pgd.compile(ins_meta).sql

    # STI variant sequence inferred cleanly from first element
    from decimal import Decimal

    from tests.test_support.dorm import CardPayment, Payment

    cp = CardPayment(booking_id=1, amount=Decimal("10.00"), card_last4="4242")
    ins_sti_many = pgd.insert(Payment).values([cp])
    assert ins_sti_many.table is CardPayment
    assert "unnest(" in pgd.compile(ins_sti_many).sql

    # Empty & non-row sequence guardrails on pgd.insert(rows)
    with pytest.raises(pgd.errors.QueryBuildError, match="cannot infer target table"):
        pgd.insert([])
    with pytest.raises(TypeError, match="expects a sequence of Table or Create"):
        pgd.insert(["not-a-row"])  # ty: ignore[no-matching-overload]


def test_logical_fk_auto_joins_include_and_join_lint() -> None:
    # Child -> read_only target auto-resolves ON child.auth_user_id = auth_user.id
    q_c2p = pgd.compile(pgd.select(ExternalOrderMirror).join(AuthUser))
    assert "JOIN auth.auth_user ON external_order_mirror.auth_user_id = auth_user.id" in q_c2p.sql

    # Read_only target -> child auto-resolves ON auth_user.id = external_order_mirror.auth_user_id
    q_p2c = pgd.compile(pgd.select(AuthUser).join(ExternalOrderMirror))
    assert (
        "JOIN ext.external_order_mirror ON auth_user.id = external_order_mirror.auth_user_id"
        in q_p2c.sql
    )

    # Read_only target.include(child) auto-resolves 1-RTT LATERAL jsonb_agg
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _AuthUserWithMirrors:
        id: int
        code: str
        external_order_mirror: list[ExternalOrderMirror]

    q_inc = pgd.compile(
        pgd.select(AuthUser).include(pgd.include(ExternalOrderMirror)).into(_AuthUserWithMirrors)
    )
    assert "WITH _pgd_inc_base AS MATERIALIZED" in q_inc.sql
    assert "external_order_mirror.auth_user_id = ANY (ARRAY (" in q_inc.sql
    assert "GROUP BY external_order_mirror.auth_user_id" in q_inc.sql

    # Symmetric logical FK name uses USING
    q_using = pgd.compile(pgd.select(ExternalOrder).join(LegacyCustomer))
    assert "JOIN legacy.legacy_customer USING (legacy_customer_id)" in q_using.sql

    # Multiple logical FKs require via= disambiguation
    with pytest.raises(pgd.errors.JoinLintError, match="ambiguous join"):
        pgd.select(ExternalOrder).join(AuthUser)
    q_via = pgd.compile(pgd.select(ExternalOrder).join(AuthUser, via=ExternalOrder.auth_user_id))
    assert "ON external_order.auth_user_id = auth_user.id" in q_via.sql

    # Unindexed logical_fk (auto_index=False) trips JoinLintError unless allow_seq_scan is set
    unindexed = pgd.select(AuthUser).join(ExternalOrder, via=ExternalOrder.approver_auth_user_code)
    with pytest.raises(pgd.errors.JoinLintError, match="unindexed FK"):
        pgd.compile(unindexed)
    assert (
        "ON auth_user.code = external_order.approver_auth_user_code"
        in pgd.compile(unindexed.allow_seq_scan(reason="audit scan")).sql
    )
