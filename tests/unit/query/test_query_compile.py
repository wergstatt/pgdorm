import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.testing import assert_compiles
from tests.test_support.dorm import Booking, CardPayment, Guest, GuestReview, Room


class IntKindType(pg.TypeTable, schema="public"):
    X = 1


OtherKind = IntKindType


class Parent(pg.Table, schema="public"):
    parent_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[Annotated[str, pg.MaxLen(length=50)]] = pg.col()


class Child(pg.Table, schema="public"):
    child_id: pg.Col[int] = pg.pk(default=pg.identity())
    parent_id: pg.Col[int] = pg.fk(Parent.parent_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    other_id: pg.Col[int] = pg.col()


class WithGen(pg.Table, schema="public"):
    with_gen_id: pg.Col[int] = pg.pk(default=pg.identity())
    a: pg.Col[int] = pg.col()
    b: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.b, cls.a * 2),)


class GoodCti(Parent, joined=True):
    score: pg.Col[int] = pg.col()
    created_at: pg.Col[datetime] = pg.col(default=pg.now())


class GenCtiParent(pg.Table, schema="public"):
    gen_cti_parent_id: pg.Col[int] = pg.pk(default=pg.identity())
    x: pg.Col[int] = pg.col()
    x2: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.x2, cls.x * 2),)


class GenCtiChild(GenCtiParent, joined=True):
    y: pg.Col[int] = pg.col()
    y2: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.y2, cls.y * 2),)


class DiscCtiRoot(pg.Table, schema="public"):
    disc_cti_root_id: pg.Col[int] = pg.pk(default=pg.identity())
    int_kind_type_id: pg.Col[OtherKind] = pg.discriminator(IntKindType)


class DiscCtiSub(DiscCtiRoot, joined=True, variant=OtherKind.X):
    val: pg.Col[int] = pg.col()


class JoinTarget(pg.Table, schema="public"):
    join_target_id: pg.Col[int] = pg.pk(default=pg.identity())


class JoinPkCov(pg.Table, temp=True):
    join_target_id: pg.Col[int] = pg.fk(
        JoinTarget.join_target_id, auto_index=False, on_delete=pg.enums.OnDelete.NO_ACTION
    )

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PrimaryKey(cls.join_target_id),)


class JoinUqCov(pg.Table, schema="public"):
    join_uq_cov_id: pg.Col[int] = pg.pk(default=pg.identity())
    join_target_id: pg.Col[int] = pg.fk(
        JoinTarget.join_target_id, auto_index=False, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    extra_id: pg.Col[int] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.extra_id), pg.Unique(cls.join_target_id, cls.extra_id))


class JoinUnidx(pg.Table, schema="public"):
    join_unidx_id: pg.Col[int] = pg.pk(default=pg.identity())
    join_target_id: pg.Col[int] = pg.fk(
        JoinTarget.join_target_id, auto_index=False, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    other_col: pg.Col[int] = pg.col()


class JoinDbl(pg.Table, schema="public"):
    join_dbl_id: pg.Col[int] = pg.pk(default=pg.identity())
    first_join_target_id: pg.Col[int] = pg.fk(
        JoinTarget.join_target_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    second_join_target_id: pg.Col[int] = pg.fk(
        JoinTarget.join_target_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )


JoinPkCovered = JoinPkCov
JoinUqCovered = JoinUqCov
JoinUnindexed = JoinUnidx
JoinDoubleRev = JoinDbl


class Unrelated(pg.Table, schema="public"):
    unrelated_id: pg.Col[int] = pg.pk(default=pg.identity())


_CTE_PARENT = pg.cte("c_parent", pg.select(Parent))
_JT_ALIAS = JoinTarget.alias("jt")


@pytest.mark.parametrize(
    ("stmt", "expected_sql"),
    [
        pytest.param(
            pg.select(Parent),
            "SELECT parent_id, name\nFROM public.parent",
            id="simple-select",
        ),
        pytest.param(
            pg.select_expr(pg.lit(OtherKind.X)),
            "SELECT $1",
            id="select-expr-enum-lit",
        ),
        pytest.param(
            pg.select_expr(Parent.name),
            "SELECT name",
            id="select-expr-col",
        ),
        pytest.param(
            pg.select(Parent).columns(pg.lead(Parent.name)),
            "SELECT lead(name)\nFROM public.parent",
            id="lead-no-offset",
        ),
        pytest.param(
            pg.select(Parent).columns(pg.lead(Parent.name, offset=2)),
            "SELECT lead(name, $1)\nFROM public.parent",
            id="lead-int4-offset",
        ),
        pytest.param(
            pg.insert_many(WithGen, [WithGen(a=1)]),
            "INSERT INTO public.with_gen (a)\n"
            "SELECT u.c0\n"
            "FROM unnest($1) WITH ORDINALITY AS u(c0, ord)\n"
            "ORDER BY u.ord",
            id="insert-many-skips-generated",
        ),
        pytest.param(
            pg.insert(GenCtiChild).values(GenCtiChild(x=1, y=2)),
            "WITH _pgdorm_cti_0 AS (\n"
            "  INSERT INTO public.gen_cti_parent (x)\n"
            "  VALUES ($1)\n"
            "  RETURNING gen_cti_parent_id, x, x2\n"
            ")\n"
            "INSERT INTO public.gen_cti_child (gen_cti_parent_id, y)\n"
            "SELECT gen_cti_parent_id, $2\n"
            "FROM _pgdorm_cti_0",
            id="cti-insert-skips-generated",
        ),
        pytest.param(
            pg.insert(GoodCti).values(GoodCti(name="x", score=9)).returning(GoodCti.name),
            "WITH _pgdorm_cti_0 AS (\n"
            "  INSERT INTO public.parent (name)\n"
            "  VALUES ($1)\n"
            "  RETURNING parent_id, name\n"
            "), _pgdorm_cti_1 AS (\n"
            "  INSERT INTO public.good_cti (parent_id, score)\n"
            "  SELECT parent_id, $2\n"
            "  FROM _pgdorm_cti_0\n"
            "  RETURNING parent_id, score, created_at\n"
            ")\n"
            "SELECT _pgdorm_cti_0.name\n"
            "FROM _pgdorm_cti_0\n"
            "JOIN _pgdorm_cti_1 USING (parent_id)",
            id="cti-insert-returning-parent-col",
        ),
        pytest.param(
            pg.insert_subtype(GoodCti, parent_id=1, score=9),
            "INSERT INTO public.good_cti (parent_id, score)\nVALUES ($1, $2)",
            id="cti-insert-subtype",
        ),
        pytest.param(
            pg.insert_subtype(GenCtiChild, gen_cti_parent_id=1, y=2),
            "INSERT INTO public.gen_cti_child (gen_cti_parent_id, y)\nVALUES ($1, $2)",
            id="cti-insert-subtype-skips-generated",
        ),
        pytest.param(
            pg.insert_subtype(DiscCtiSub, disc_cti_root_id=1, val=5),
            "INSERT INTO public.disc_cti_sub (disc_cti_root_id, int_kind_type_id, val)\n"
            "VALUES ($1, $2, $3)",
            id="cti-insert-subtype-injects-discriminator",
        ),
        pytest.param(
            pg.select(JoinTarget).join(JoinPkCovered),
            "SELECT join_target.join_target_id\n"
            "FROM public.join_target\n"
            "JOIN pg_temp.join_pk_cov USING (join_target_id)",
            id="join-pk-covered-fk",
        ),
        pytest.param(
            pg.select(JoinTarget).join(JoinUqCovered),
            "SELECT join_target.join_target_id\n"
            "FROM public.join_target\n"
            "JOIN public.join_uq_cov USING (join_target_id)",
            id="join-unique-covered-fk",
        ),
        pytest.param(
            pg.select(JoinUqCovered).join(_JT_ALIAS, via=JoinUqCovered.join_target_id),
            "SELECT join_uq_cov.join_uq_cov_id, join_uq_cov.join_target_id, "
            "join_uq_cov.extra_id\n"
            "FROM public.join_uq_cov\n"
            "JOIN public.join_target AS jt "
            "ON join_uq_cov.join_target_id = jt.join_target_id",
            id="join-aliased-via-fk",
        ),
        pytest.param(
            pg.select(Parent).join_cte(_CTE_PARENT, _CTE_PARENT.col("parent_id"), Parent.parent_id),
            "SELECT parent.parent_id, parent.name\n"
            "FROM public.parent\n"
            "JOIN public.c_parent ON c_parent.parent_id = parent.parent_id",
            id="join-cte-from-table",
        ),
        pytest.param(
            pg.select(_CTE_PARENT)
            .columns(_CTE_PARENT.col("parent_id"))
            .join_cte(_CTE_PARENT, _CTE_PARENT.col("parent_id"), _CTE_PARENT.col("parent_id")),
            "SELECT c_parent.parent_id\n"
            "FROM c_parent\n"
            "JOIN c_parent ON c_parent.parent_id = c_parent.parent_id",
            id="join-cte-from-cte",
        ),
    ],
)
def test_canonical_query_compilation(stmt: Any, expected_sql: str) -> None:
    assert_compiles(stmt, expected_sql)


_CAST_EXPR = Parent.name.cast("text")
_BAD_DELETE: Any = pg.delete(Parent).where(Parent.parent_id == 1)
_WRONG_PATCH: Any = pg.Patch(Child, other_id=1)


@pytest.mark.parametrize(
    ("action", "exc_cls", "match"),
    [
        pytest.param(lambda: _CAST_EXPR == None, TypeError, "is_null", id="eq-none"),  # noqa: E711
        pytest.param(lambda: _CAST_EXPR != None, TypeError, "is_not_null", id="ne-none"),  # noqa: E711
        pytest.param(
            lambda: _CAST_EXPR.filter(Parent.name == "a"),
            TypeError,
            "aggregate",
            id="filter-non-agg",
        ),
        pytest.param(lambda: _CAST_EXPR.over(), TypeError, "window", id="over-non-win"),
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
            lambda: pg.tuple_(Parent.parent_id, Parent.name) == (1,),
            ValueError,
            "arity mismatch",
            id="tuple-arity",
        ),
        pytest.param(
            lambda: pg.cte("c", _BAD_DELETE),
            pg.QueryBuildError,
            "returning",
            id="write-cte-missing-returning",
        ),
        pytest.param(
            lambda: pg.select(Parent).for_update(nowait=True, skip_locked=True),
            ValueError,
            "nowait=True and skip_locked=True",
            id="lock-nowait-skip-locked",
        ),
        pytest.param(
            lambda: pg.select(Parent).allow_seq_scan(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-seq-scan-reason",
        ),
        pytest.param(
            lambda: pg.delete(Parent).allow_full_table(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-delete-reason",
        ),
        pytest.param(
            lambda: pg.update(Parent).allow_full_table(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-update-reason",
        ),
        pytest.param(
            lambda: pg.compile(pg.insert(Parent)),
            ValueError,
            r"no \.values",
            id="insert-no-values",
        ),
        pytest.param(
            lambda: pg.compile(pg.insert_many(Parent, [])),
            ValueError,
            "at least 1 row",
            id="insert-many-empty",
        ),
        pytest.param(
            lambda: pg.compile(pg.update(Parent).where(Parent.parent_id == 1)),
            ValueError,
            r"at least one \.set",
            id="update-no-set",
        ),
        pytest.param(
            lambda: pg.update(Parent).patch(_WRONG_PATCH),
            TypeError,
            "Cannot apply Patch",
            id="update-wrong-patch",
        ),
        pytest.param(
            lambda: pg.compile(pg.merge(Parent)),
            ValueError,
            r"requires \.using",
            id="merge-no-using",
        ),
        pytest.param(
            lambda: pg.compile(pg.merge(Parent).using(Child)),
            ValueError,
            r"requires \.on",
            id="merge-no-on",
        ),
        pytest.param(
            lambda: pg.insert_subtype(Parent, name="x"),
            ValueError,
            "not a joined=True CTI subtype",
            id="insert-subtype-non-cti",
        ),
        pytest.param(
            lambda: pg.compile(pg.insert(GoodCti)),
            ValueError,
            r"no \.values",
            id="cti-insert-no-values",
        ),
        pytest.param(
            lambda: pg.compile(
                pg.insert(GoodCti).values(GoodCti(name="x", score=1)).on_conflict_do_nothing()
            ),
            ValueError,
            "ON CONFLICT",
            id="cti-insert-on-conflict",
        ),
        pytest.param(
            lambda: pg.compile(
                pg.insert(GoodCti)
                .values(GoodCti(name="x", score=1))
                .returning(pg.old(GoodCti.name))
            ),
            ValueError,
            "OLD",
            id="cti-insert-returning-old",
        ),
        pytest.param(
            lambda: pg.insert_subtype(GoodCti, name="parent_col"),
            pg.QueryBuildError,
            "Unknown or parent-owned",
            id="cti-insert-subtype-parent-col",
        ),
        pytest.param(
            lambda: pg.compile(pg.insert_subtype(GoodCti, parent_id=1)),
            TypeError,
            "missing required",
            id="cti-insert-subtype-missing-col",
        ),
        pytest.param(
            lambda: pg.compile(
                pg.update(GoodCti)
                .set(score=10)
                .where(GoodCti.parent_id == 1)
                .returning(pg.new(GoodCti.name))
            ),
            pg.QueryBuildError,
            r"RETURNING NEW\.name must name a column of 'good_cti'",
            id="cti-update-returning-new-parent",
        ),
    ],
)
def test_expr_and_statement_guardrails(
    action: Callable[[], Any], exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        action()


_BAD_CTE_AS_TBL: Any = _CTE_PARENT
_BAD_TBL_AS_CTE: Any = Parent


@pytest.mark.parametrize(
    ("action", "exc_cls", "match"),
    [
        pytest.param(
            lambda: pg.select(Child).join(Parent, via=(Child.parent_id, Parent.parent_id)),
            pg.JoinLintError,
            "single table",
            id="via-multi-table",
        ),
        pytest.param(
            lambda: pg.select(Child).join(Parent, via=()),
            TypeError,
            "Col or non-empty tuple",
            id="via-empty-tuple",
        ),
        pytest.param(
            lambda: pg.select(Child).join(Parent, via=Child.other_id),
            pg.JoinLintError,
            "No foreign key matching",
            id="via-non-fk-col",
        ),
        pytest.param(
            lambda: pg.select(JoinUnindexed).join(_JT_ALIAS, via=JoinUnindexed.other_col),
            pg.JoinLintError,
            "No foreign key matching",
            id="aliased-non-fk-rejected",
        ),
        pytest.param(
            lambda: pg.select(JoinPkCovered).join(
                _JT_ALIAS, via=JoinPkCovered.join_target_id, require_using=True
            ),
            pg.JoinLintError,
            "cannot use USING",
            id="aliased-require-using",
        ),
        pytest.param(
            lambda: pg.compile(pg.select(JoinTarget).join(JoinUnindexed)),
            pg.JoinLintError,
            "unindexed FK",
            id="unindexed-fk-lint",
        ),
        pytest.param(
            lambda: pg.select(JoinTarget).join(JoinDoubleRev),
            pg.JoinLintError,
            "ambiguous join",
            id="ambiguous-reverse-fk",
        ),
        pytest.param(
            lambda: pg.select(JoinTarget).join(Unrelated),
            pg.JoinLintError,
            "No foreign key relationship",
            id="unrelated-tables",
        ),
        pytest.param(
            lambda: pg.select(Parent).join(_BAD_CTE_AS_TBL),
            TypeError,
            "join_cte",
            id="join-rejects-cte",
        ),
        pytest.param(
            lambda: pg.select(Parent).join_cte(_BAD_TBL_AS_CTE, Parent.parent_id, Parent.parent_id),
            TypeError,
            "Cte or CteRef",
            id="join-cte-rejects-table",
        ),
        pytest.param(
            lambda: pg.select(Parent).join_cte(
                _CTE_PARENT, pg.lit(1), _CTE_PARENT.col("parent_id")
            ),
            TypeError,
            "Unsupported left join column",
            id="join-cte-bad-left",
        ),
        pytest.param(
            lambda: pg.select(Parent).join_cte(_CTE_PARENT, Parent.parent_id, pg.lit(1)),
            TypeError,
            "Unsupported right join column",
            id="join-cte-bad-right",
        ),
        pytest.param(
            lambda: pg.select(_CTE_PARENT).join(Parent),
            TypeError,
            "Cannot join a Table",
            id="select-cte-join-table",
        ),
    ],
)
def test_join_and_cte_guardrails(
    action: Callable[[], Any], exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        action()


_CARD_SCOPE = "payment_method_type_id = $"


def test_sti_variant_select_is_scoped_to_its_discriminator() -> None:
    assert _CARD_SCOPE in pg.compile(pg.select(CardPayment).where(CardPayment.amount > 1)).sql


def test_sti_variant_delete_is_scoped_to_its_discriminator() -> None:
    compiled = pg.compile(pg.delete(CardPayment).where(CardPayment.amount > 1))
    assert _CARD_SCOPE in compiled.sql, compiled.sql
    full = pg.compile(pg.delete(CardPayment).allow_full_table(reason="wipe cards only"))
    assert _CARD_SCOPE in full.sql, full.sql


def test_sti_variant_update_is_scoped_to_its_discriminator() -> None:
    compiled = pg.compile(pg.update(CardPayment).set(amount=5).where(CardPayment.amount > 1))
    assert _CARD_SCOPE in compiled.sql, compiled.sql
    full = pg.compile(pg.update(CardPayment).set(amount=5).allow_full_table(reason="reprice cards"))
    assert _CARD_SCOPE in full.sql, full.sql


def test_sti_variant_join_and_alias_are_scoped_to_discriminator() -> None:
    joined = pg.compile(pg.select(Booking).join(CardPayment, kind=pg.enums.JoinKind.LEFT))
    assert "LEFT JOIN desk.payment ON" in joined.sql
    assert "payment.payment_method_type_id = $1" in joined.sql
    cp_alias = CardPayment.alias("cp")
    aliased = pg.compile(pg.select(cp_alias).where(cp_alias.amount > 0))
    assert "cp.payment_method_type_id = $1" in aliased.sql


class UnitIdxAuthor(pg.Table, schema="public"):
    unit_idx_author_id: pg.Col[int] = pg.pk(default=pg.identity())


class UnitIdxBook(pg.Table, schema="public"):
    unit_idx_book_id: pg.Col[int] = pg.pk(default=pg.identity())
    unit_idx_author_id: pg.Col[int] = pg.fk(
        UnitIdxAuthor.unit_idx_author_id, auto_index=False, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    other_col: pg.Col[int] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(cls.other_col),
            pg.Index(cls.unit_idx_author_id),
        )


def test_join_lint_accepts_fk_covered_by_explicit_index() -> None:
    compiled = pg.compile(pg.select(UnitIdxAuthor).join(UnitIdxBook))
    assert "USING (unit_idx_author_id)" in compiled.sql


class _AuthScope:
    class Account(pg.Table, schema="unit_auth"):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())


class AuthLogin(pg.Table, schema="unit_auth"):
    auth_login_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(
        _AuthScope.Account.account_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )


class _BillingScope:
    class Account(pg.Table, schema="unit_billing"):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())


def test_join_resolution_respects_referenced_schema() -> None:
    with pytest.raises(pg.JoinLintError):
        pg.compile(pg.select(AuthLogin).join(_BillingScope.Account))


class UnitCtiAnimal(pg.Table, schema="public"):
    unit_cti_animal_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()


class UnitCtiDog(UnitCtiAnimal, joined=True):
    nickname: pg.Col[str | None] = pg.col()
    good_boy: pg.Col[bool] = pg.col(default=True)
    tags: pg.Col[list[str]] = pg.col(default_factory=list)


def test_insert_subtype_allows_omitting_nullable_and_defaulted_columns() -> None:
    compiled = pg.compile(pg.insert_subtype(UnitCtiDog, unit_cti_animal_id=1))
    assert compiled.sql.startswith("INSERT INTO public.unit_cti_dog")
    assert "good_boy" in compiled.sql
    assert "tags" in compiled.sql
    assert "nickname" not in compiled.sql


def test_func_name_cannot_smuggle_raw_sql() -> None:
    for bad in ("now() --", "a.b.c", "1bad", "", "pg_sleep(1); SELECT 1", "a."):
        with pytest.raises(ValueError, match="Invalid SQL function name"):
            pg.func(bad)


def test_typed_window_frame_and_operator_precedence() -> None:
    q = pg.select(Parent).columns(
        pg.sum(Parent.parent_id)
        .over(
            order_by=[Parent.parent_id.asc()],
            frame=pg.rows_between(
                (2, pg.enums.FrameOffsetDir.PRECEDING), (1, pg.enums.FrameOffsetDir.FOLLOWING)
            ),
        )
        .alias("s1"),
        pg.sum(Parent.parent_id)
        .over(
            order_by=[Parent.parent_id.asc()],
            frame=pg.range_between(pg.enums.FrameBoundKind.UNBOUNDED_PRECEDING),
        )
        .alias("s2"),
        pg.sum(Parent.parent_id)
        .over(
            order_by=[Parent.parent_id.asc()],
            frame=pg.groups_between(
                pg.enums.FrameBoundKind.CURRENT_ROW, pg.enums.FrameBoundKind.UNBOUNDED_FOLLOWING
            ),
        )
        .alias("s3"),
    )
    compiled = pg.compile(q)
    assert "ROWS BETWEEN 2 PRECEDING AND 1 FOLLOWING" in compiled.sql
    assert "RANGE UNBOUNDED PRECEDING" in compiled.sql
    assert "GROUPS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING" in compiled.sql

    # Raw string frame is rejected as a SQL-injection vector
    raw_frame: Any = "ROWS UNBOUNDED PRECEDING) --"
    with pytest.raises(TypeError, match="WindowFrame"):
        pg.sum(Parent.parent_id).over(frame=raw_frame)

    bad_bound: Any = "raw_sql"
    with pytest.raises(TypeError, match="FrameBoundKind"):
        pg.sum(Parent.parent_id).over(frame=pgt.WindowFrame(start=bad_bound))

    bad_offset: Any = (-1, pg.enums.FrameOffsetDir.PRECEDING)
    with pytest.raises(ValueError, match="non-negative integer"):
        pg.sum(Parent.parent_id).over(frame=pgt.WindowFrame(start=bad_offset))

    bad_dir: Any = (1, "sideways")
    with pytest.raises(TypeError, match="FrameOffsetDir"):
        pg.sum(Parent.parent_id).over(frame=pgt.WindowFrame(start=bad_dir))

    # Non-associative comparison parenthesization (O6)
    chained = pg.compile(pg.select(Parent).where((Parent.parent_id == 1) == True))  # noqa: E712
    assert "(parent_id = $1) = $2" in chained.sql


def test_sum_of_int4_is_typed_as_int8() -> None:
    compiled = pg.compile(
        pg.select(Room)
        .columns(pg.sum(Room.max_weight_kg).alias("total"))
        .having(pg.sum(Room.max_weight_kg) > 5_000_000_000)
    )
    assert compiled.param_types[-1] == "BIGINT"
    # sum(int8) -> numeric; sum(Expr) preserves/widens correctly; lateral_jsonb without search_path
    big_sum = pg.compile(
        pg.select(Parent).columns(pg.sum(Parent.parent_id)).having(pg.sum(Parent.parent_id) > 1)
    )
    assert big_sum.param_types[-1] == "NUMERIC"
    lat_no_schema = pg.compile(
        pg.lateral_jsonb(
            Parent,
            Child,
            on=(Child.parent_id, Parent.parent_id),
            fields=(Child.child_id,),
            alias="children",
        )
    )
    assert "FROM public.parent" in lat_no_schema.sql


def test_numeric_binds_values_beyond_28_significant_digits() -> None:
    compiled = pg.compile(pg.select(GuestReview).where(GuestReview.score == Decimal(10**30)))
    assert compiled.param_types == ("NUMERIC",)


_SHAPE_HASH_SNIPPET = """
import pgdorm as pg

class T(pg.Table, schema="public"):
    t_id: pg.Col[int] = pg.pk()

print(pg.compile(pg.select(T).where(T.t_id == 1)).shape_hash)
"""


def test_shape_hash_is_stable_across_processes() -> None:
    hashes = {
        subprocess.run(
            [sys.executable, "-c", _SHAPE_HASH_SNIPPET],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for _ in range(3)
    }
    assert len(hashes) == 1, hashes
    # M8 / O14: pre-resolved RustPgType on every Col unifies SQL/canonical/OID vocabularies
    rt = Parent.parent_id.rust_pg_type
    assert rt.sql == "BIGINT"
    assert rt.canonical == "bigint"
    assert rt.oid == 20


def test_on_conflict_do_update_compile_and_guardrails() -> None:

    q1 = pg.compile(
        pg.insert(Guest)
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=5))
        .on_conflict_do_update(
            Guest.email,
            update_cols=(Guest.first_name,),
            peanut_points=pg.excluded(Guest.peanut_points),
            where=Guest.peanut_points < 100,
        )
        .returning(Guest)
    )
    assert "ON CONFLICT (email) DO UPDATE SET\n" in q1.sql
    assert "first_name = EXCLUDED.first_name" in q1.sql
    assert "peanut_points = EXCLUDED.peanut_points" in q1.sql
    assert "WHERE guest.peanut_points < $" in q1.sql

    # Single-column DO UPDATE + UNSET skip + InsertMany ON CONFLICT DO NOTHING / DO SELECT
    q_single = pg.compile(
        pg.insert(Guest)
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=5))
        .on_conflict_do_update(Guest.email, first_name="Fixed", peanut_points=pg.UNSET)
    )
    assert "ON CONFLICT (email) DO UPDATE SET first_name = $12" in q_single.sql

    q_many_dn = pg.compile(
        pg.insert_many(
            Guest, [Guest(email="a@herd.org", first_name="L", last_name="Herd", peanut_points=1)]
        ).on_conflict_do_nothing(Guest.email)
    )
    assert "ON CONFLICT (email) DO NOTHING" in q_many_dn.sql

    q_many_ds = pg.compile(
        pg.insert_many(
            Guest, [Guest(email="a@herd.org", first_name="L", last_name="Herd", peanut_points=1)]
        ).on_conflict_do_select(Guest.email, for_lock=pg.enums.RowLockMode.UPDATE)
    )
    assert "ON CONFLICT (email) DO SELECT FOR UPDATE" in q_many_ds.sql
    assert q_many_ds.requires_pg19

    # Guardrails
    with pytest.raises(pg.QueryBuildError, match="at least one conflict target"):
        pg.insert(Guest).on_conflict_do_update(first_name="x")
    with pytest.raises(pg.QueryBuildError, match="Unknown column"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, update_cols=(Parent.name,))
    with pytest.raises(pg.QueryBuildError, match="Unknown columns"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, bogus=1)
    with pytest.raises(pg.QueryBuildError, match="generated column"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, full_name=1)
    with pytest.raises(pg.QueryBuildError, match="at least one column assignment"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, first_name=pg.UNSET)


def test_open_expression_algebra_compile_precedence_and_guardrails() -> None:

    # Precedence: (n + 1) * 2 keeps parens; n + 2 * 3 omits them; n - (n - 1) keeps parens
    q_math = pg.compile(
        pg.select(Guest).columns(
            ((Guest.peanut_points + 1) * 2).alias("m1"),
            (Guest.peanut_points + Guest.peanut_points * 3).alias("m2"),
            (Guest.peanut_points / 2 % 3).alias("m3"),
            (Guest.peanut_points - (Guest.peanut_points - 1)).alias("m4"),
            Guest.first_name.concat("!").collate("C").alias("c_name"),
            Guest.created_at.at_time_zone("UTC").alias("ts_utc"),
            Guest.created_at.at_time_zone(pg.lit("Europe/Berlin")).alias("ts_ber"),
            pg.case(
                (Guest.peanut_points > 10, "hi"), (Guest.peanut_points > 0, "mid"), else_="low"
            ).alias("tier"),
            pg.case((Guest.peanut_points > 0, 1)).alias("flag"),
        )
    )
    assert "(peanut_points + $1) * $2" in q_math.sql
    assert "peanut_points + peanut_points * $3" in q_math.sql
    assert "peanut_points / $4 % $5" in q_math.sql
    assert "peanut_points - (peanut_points - $6)" in q_math.sql
    assert 'COLLATE "C"' in q_math.sql
    assert "AT TIME ZONE" in q_math.sql
    assert "CASE WHEN" in q_math.sql
    assert "ELSE" in q_math.sql

    # Predicates: between, is_true/false, ne_all, JSONB ops, and subqueries
    sub = pg.select(Room).columns(Room.room_id).where(Room.room_id == Guest.peanut_points)
    q_pred = pg.compile(
        pg.select(Guest).where(
            Guest.peanut_points.between(1, 10)
            & Guest.peanut_points.not_between(20, 30)
            & Guest.marketing_opt_in.is_true()
            & Guest.marketing_opt_in.is_false()
            & Guest.marketing_opt_in.is_not_true()
            & Guest.marketing_opt_in.is_not_false()
            & Guest.peanut_points.ne_all([1, 2])
            & Guest.preferences.json_has_key("k")
            & Guest.preferences.json_path_exists("$.a")
            & (Guest.preferences.json_get("a").json_text(0) == "x")
            & (Guest.preferences.json_path(["a", "b"]).json_text("c") == "y")
            & pg.exists(sub)
            & pg.not_exists(sub)
            & pg.in_subquery(Guest.peanut_points, sub)
            & pg.not_in_subquery(Guest.peanut_points + 1, sub)
            & (Guest.peanut_points > pg.subquery(pg.select(Room).columns(pg.max(Room.room_id))))
        )
    )
    for frag in (
        "BETWEEN",
        "NOT BETWEEN",
        "IS TRUE",
        "IS FALSE",
        "IS NOT TRUE",
        "IS NOT FALSE",
        "<> ALL(",
        " ? ",
        " @? cast(",
        " -> ",
        " ->> ",
        " #> ",
        "EXISTS (",
        "NOT EXISTS (",
        " IN (",
        " NOT IN (",
    ):
        assert frag in q_pred.sql, (frag, q_pred.sql)

    with pytest.raises(ValueError, match="at least one"):
        pg.case()
    with pytest.raises(ValueError, match="collation"):
        Guest.first_name.collate("")


def test_merge_target_validation_and_unnest_select_sources() -> None:

    with pytest.raises(pg.QueryBuildError, match="at least one column mapping"):
        pg.merge(Guest).when_matched_update()
    with pytest.raises(pg.QueryBuildError, match="Unknown target column"):
        pg.merge(Guest).when_matched_update(typo=Guest.peanut_points)
    with pytest.raises(pg.QueryBuildError, match="generated column"):
        pg.merge(Guest).when_not_matched_insert(full_name=Guest.peanut_points)
    with pytest.raises(pg.QueryBuildError, match="at least 1 row"):
        pg.merge(Guest).using_rows([])

    c1 = pg.compile(
        pg.merge(Guest)
        .using_rows([Guest(email="a@herd.org", first_name="A", last_name="Herd", peanut_points=1)])
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points)
        .when_not_matched_insert(email=Guest.email, peanut_points=Guest.peanut_points)
    )
    c2 = pg.compile(
        pg.merge(Guest)
        .using_rows(
            [
                Guest(email="a@herd.org", first_name="A", last_name="Herd", peanut_points=1),
                Guest(email="b@herd.org", first_name="B", last_name="Herd", peanut_points=2),
            ]
        )
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points)
        .when_not_matched_insert(email=Guest.email, peanut_points=Guest.peanut_points)
    )
    assert "FROM unnest(" in c1.sql
    assert c1.cacheable
    assert c1.shape_hash == c2.shape_hash


def test_default_filter_returning_none_emits_no_where_clause() -> None:
    class OptFilterRow(pg.Table, schema="public"):
        opt_filter_row_id: pg.Col[int] = pg.pk(default=pg.identity())
        label: pg.Col[str] = pg.col()

        @classmethod
        def __default_filter__(cls) -> pg.Expr[bool] | None:
            return None

    compiled = pg.compile(pg.select(OptFilterRow))
    assert "WHERE" not in compiled.sql


def test_insert_default_values_without_values_call() -> None:
    class IdentityNode(pg.Table, schema="public"):
        identity_node_id: pg.Col[int] = pg.pk(default=pg.identity())

    class OptionalNode(pg.Table, schema="public"):
        optional_node_id: pg.Col[int] = pg.pk(default=pg.identity())
        label: pg.Col[str | None] = pg.col(default=None)

    class RequiredNode(pg.Table, schema="public"):
        required_node_id: pg.Col[int] = pg.pk()

    c1 = pg.compile(pg.insert(IdentityNode).returning(IdentityNode))
    assert c1.sql == "INSERT INTO public.identity_node\nDEFAULT VALUES\nRETURNING identity_node_id"

    c2 = pg.compile(pg.insert(OptionalNode).returning(OptionalNode))
    assert c2.sql == (
        "INSERT INTO public.optional_node (label)\nVALUES ($1)\nRETURNING optional_node_id, label"
    )

    with pytest.raises(ValueError, match="Insert statement has no \\.values"):
        pg.compile(pg.insert(RequiredNode).returning(RequiredNode))

    class GuestbookEntry(pg.Table, schema="public"):
        guestbook_entry_id: pg.Col[int] = pg.pk(default=pg.identity())
        doodle: pg.Col[str | None]

    # A nullable column without a default is a required constructor field yet still optional SQL.
    c3 = pg.compile(pg.insert(GuestbookEntry).returning(GuestbookEntry))
    assert c3.sql == (
        "INSERT INTO public.guestbook_entry (doodle)\n"
        "VALUES ($1)\n"
        "RETURNING guestbook_entry_id, doodle"
    )


def test_updated_at_is_touched_on_every_update_and_stamps_are_never_written() -> None:
    # UPDATE re-stamps Booking.updated_at at a fixed, final SET position (constant SQL shape).
    upd = pg.compile(pg.update(Booking).set(reference_code="BK-2").where(Booking.booking_id == 1))
    assert upd.sql.endswith("  reference_code = $1,\n  updated_at = now()\nWHERE booking_id = $2")
    # Guest opts into created_at only, so its updates stay untouched.
    guest_upd = pg.update(Guest).set(last_name="Tusk").where(Guest.guest_id == 1)
    assert "updated_at" not in pg.compile(guest_upd).sql

    for stamp in ("created_at", "updated_at"):
        with pytest.raises(pg.QueryBuildError, match="maintains created_at/updated_at stamps"):
            pg.update(Booking).set(**{stamp: datetime(2026, 1, 1, tzinfo=UTC)})

    with pytest.raises(pg.SchemaLintError, match=r"requires `Col\[datetime\]`"):

        class NaiveStamp(pg.Table, schema="public"):
            naive_stamp_id: pg.Col[int] = pg.pk()
            updated_at: pg.Col[datetime | None] = pg.updated_at()


def test_upsert_and_merge_update_arms_touch_updated_at_unless_mapped() -> None:
    class StageBookingNote(pg.Table, temp=True):
        reference_code: pg.Col[str]
        confirmation_note: pg.Col[str]

    class NotedBooking(pg.Table, schema="public"):
        noted_booking_id: pg.Col[int] = pg.pk(default=pg.identity())
        reference_code: pg.Col[str] = pg.col(unique=True)
        confirmation_note: pg.Col[str]
        updated_at: pg.Col[datetime] = pg.updated_at()

    upsert = (
        pg.insert(NotedBooking)
        .values(NotedBooking(reference_code="BK-1", confirmation_note="late"))
        .on_conflict_do_update(
            NotedBooking.reference_code,
            confirmation_note=pg.excluded(NotedBooking.confirmation_note),
        )
    )
    assert pg.compile(upsert).sql.endswith(
        "  confirmation_note = EXCLUDED.confirmation_note,\n  updated_at = now()"
    )
    merge = pg.merge(NotedBooking).using(StageBookingNote).on(NotedBooking.reference_code)
    touched = merge.when_matched_update(confirmation_note=StageBookingNote.confirmation_note)
    assert "    confirmation_note = s.confirmation_note,\n    updated_at = now()" in (
        pg.compile(touched).sql
    )
    mapped = merge.when_matched_update(updated_at=StageBookingNote.confirmation_note)
    assert "updated_at = now()" not in pg.compile(mapped).sql
