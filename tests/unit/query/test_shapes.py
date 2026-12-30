"""Unit tests for `pgd.Shape`, `ShapeAlias`, scope checks, and build-time query validation."""

import importlib
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, ClassVar

import pytest

import pgdorm as pgd
from pgdorm import model as pgm
from pgdorm import typing as pgt
from pgdorm.enums import AsofDirection, JoinKind, LateralJoinKind
from pgdorm.migrate import MigrationApp, snapshot_from_tables
from pgdorm.testing import inspect_coverage
from tests.test_support.dorm import (
    Booking,
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    GuestReview,
    Rate,
    Region,
    Room,
    SpeciesType,
    StageGuestFeed,
)
from tests.test_support.model_fixtures import SameNameA


@dataclass(frozen=True, slots=True)
class GroupStatsDto:
    grp: str
    n: int
    top: int | None


class PerGroup(pgd.Shape):
    """Reusable grouped aggregation shape across Guest / Room queries."""

    LABEL: ClassVar[str] = "per_group"
    _internal_tag: str = "ignored"
    grp: pgd.Col[str]
    n: pgd.Col[int]
    top: pgd.Col[int | None]


class BaseCountShape(pgd.Shape, abstract=True):
    n: pgd.Col[int]


class ExtendedGroupShape(BaseCountShape):
    grp: pgd.Col[str] = pgd.col()


class SubclassedGroupShape(ExtendedGroupShape):
    top: pgd.Col[int | None]


@dataclass(frozen=True, slots=True)
class TagPayload:
    label: str


class RichCodecShape(pgd.Shape):
    species_type_id: pgd.Col[SpeciesType]
    payload: pgd.Col[TagPayload] = pgd.jsonb()
    span: pgd.Col[pgd.types.Range[date]]


def _guest_group_query() -> pgt.Select[tuple[str, int, int | None]]:
    return (
        pgd.select(Guest)
        .columns(
            Guest.last_name.alias("grp"),
            pgd.fn.count().alias("n"),
            pgd.fn.max(Guest.peanut_points).alias("top"),
        )
        .group_by(Guest.last_name)
    )


@pytest.mark.unit
def test_shape_metadata_inheritance_aliases_and_non_table_rejection() -> None:
    info = pgm.ShapeInfo.of(PerGroup)
    assert info.name == "per_group"
    assert not info.abstract
    assert info.column_order == ("grp", "n", "top")
    assert PerGroup.grp.qualifier == "per_group"
    assert PerGroup.top.nullable is True
    assert PerGroup.n.nullable is False
    assert isinstance(PerGroup.grp.node, pgm.ColNode)
    assert PerGroup.grp.node.table == "per_group"
    assert PerGroup.grp.node.schema is None
    assert pgm.ShapeInfo.try_of(Guest) is None
    assert not pgm.is_concrete_shape(Guest)
    src_mod = importlib.import_module("pgdorm.query._ast._sources")
    assert src_mod.source_alias_name(PerGroup) == "per_group"
    with pytest.raises(TypeError, match="Expected a pgdorm Shape or ShapeAlias"):
        pgm.ShapeInfo.of(Guest)

    # Abstract & concrete Shape inheritance
    ext_info = pgm.ShapeInfo.of(SubclassedGroupShape)
    assert ext_info.name == "subclassed_group_shape"
    assert ext_info.column_order == ("n", "grp", "top")
    assert SubclassedGroupShape.grp.qualifier == "subclassed_group_shape"
    assert RichCodecShape.payload.is_jsonb is True

    # Instantiation is forbidden at runtime
    with pytest.raises(TypeError, match=r"PerGroup is a pgd\.Shape.*cannot be instantiated"):
        PerGroup(*(None,))  # ty: ignore[invalid-argument-type]

    # Aliasing a concrete Shape works and rejects abstract / invalid inputs
    other = PerGroup.alias("other_grp")
    assert isinstance(other, pgt.ShapeAlias)
    assert other.alias_name == "other_grp"
    assert other.__name__ == "PerGroup(other_grp)"
    assert pgm.ShapeInfo.of(other).name == "other_grp"
    assert other.grp.qualifier == "other_grp"
    assert isinstance(other.grp.node, pgm.ColNode)
    assert other.grp.node.schema is None
    with pytest.raises(AttributeError, match="no column 'missing'"):
        _ = other.missing

    with pytest.raises(TypeError, match="Cannot alias abstract Shape"):
        pgd.Shape.alias("x")
    with pytest.raises(TypeError, match="Cannot alias abstract Shape BaseCountShape"):
        BaseCountShape.alias("x")
    with pytest.raises(TypeError, match=r"ShapeAlias expects a concrete pgd\.Shape"):
        pgm.ShapeAlias(BaseCountShape, "x")
    with pytest.raises(ValueError, match="non-empty string"):
        PerGroup.alias("   ")
    with pytest.raises(pgd.errors.SchemaLintError, match="63-byte identifier limit"):
        PerGroup.alias("a" * 64)

    # Column named `alias` shadows Shape.alias() with a clear error pointing to ShapeAlias(...)
    class ShadowAliasShape(pgd.Shape):
        alias: pgd.Col[str]  # ty: ignore[incompatible-attribute-override]

    with pytest.raises(TypeError, match=r"ShapeAlias\(ShadowAliasShape"):
        ShadowAliasShape.alias("x")  # ty: ignore[not-callable]
    explicit_alias = pgm.ShapeAlias(ShadowAliasShape, "sa")
    assert explicit_alias.alias_name == "sa"

    # Non-Table rejections: Registry, MigrationApp, snapshot_from_tables, DML, direct select()
    for err_cls, pat, bad_fn in (
        (TypeError, "Registry expects", lambda: pgd.Registry(PerGroup)),  # ty: ignore[invalid-argument-type]
        (TypeError, "MigrationApp positional", lambda: MigrationApp(PerGroup)),  # ty: ignore[invalid-argument-type]
        (
            TypeError,
            r"MigrationApp\(tables=\.\.\.\) expects",
            lambda: MigrationApp(tables=PerGroup, schema="desk"),  # ty: ignore[invalid-argument-type]
        ),
        (TypeError, "Expected a Table class", lambda: snapshot_from_tables(PerGroup)),  # ty: ignore[invalid-argument-type]
        (pgd.errors.QueryBuildError, r"concrete pg\.Table", lambda: pgd.insert(PerGroup)),  # ty: ignore[no-matching-overload]
        (
            pgd.errors.QueryBuildError,
            r"concrete pg\.Table",
            lambda: pgd.insert(PerGroup).values([]),  # ty: ignore[no-matching-overload]
        ),
        (pgd.errors.QueryBuildError, r"concrete pg\.Table", lambda: pgd.update(PerGroup)),  # ty: ignore[invalid-argument-type]
        (pgd.errors.QueryBuildError, r"concrete pg\.Table", lambda: pgd.delete(PerGroup)),  # ty: ignore[invalid-argument-type]
        (pgd.errors.QueryBuildError, r"concrete pg\.Table", lambda: pgd.merge(PerGroup)),
        (pgd.errors.QueryBuildError, r"concrete pg\.Table", lambda: pgd.truncate(PerGroup)),  # ty: ignore[invalid-argument-type]
    ):
        with pytest.raises(err_cls, match=pat):
            bad_fn()
    with pytest.raises(pgd.errors.QueryBuildError, match=r"concrete pg\.Table"):
        pgd.update_many(PerGroup, [{"grp": "a"}], fields=(PerGroup.n,))
    with pytest.raises(pgd.errors.QueryBuildError, match=r"cannot query pgd\.Shape 'PerGroup'"):
        pgd.select(PerGroup)


@pytest.mark.unit
def test_shape_definition_lint_guardrails() -> None:
    for bad_kw, err_cls, pat in (
        ({"schema": "desk"}, pgd.errors.SchemaLintError, "schema-less"),
        ({"name": "custom"}, pgd.errors.SchemaLintError, "explicit `name=`"),
        ({"read_only": True}, TypeError, "unexpected Shape keyword"),
        ({"abstract": "yes"}, TypeError, "`abstract=` must be a bool"),
    ):
        with pytest.raises(err_cls, match=pat):
            type("_BadKwShape", (pgd.Shape,), {"__annotations__": {"x": pgd.Col[int]}}, **bad_kw)

    for ns, pat in (
        ({"Meta": type("Meta", (), {})}, "inner `class Meta`"),
        ({"__constraints__": classmethod(lambda _cls: ())}, "`__constraints__` is a table hook"),
        ({"ck": pgd.Check(Guest.peanut_points > 0)}, r"Check is not valid on pgd\.Shape"),
    ):
        with pytest.raises(pgd.errors.SchemaLintError, match=pat):
            type("_BadNsShape", (pgd.Shape,), {"__annotations__": {"x": pgd.Col[int]}, **ns})

    class _ComboMeta(pgt.ShapeMeta, pgt.TableMeta):
        pass

    tbl_bases: tuple[type, ...] = (Guest, pgd.Shape)
    with pytest.raises(pgd.errors.SchemaLintError, match="cannot inherit from Table"):
        _ComboMeta("_TblShape", tbl_bases, {"__annotations__": {"x": pgd.Col[int]}})

    class _PlainColCarrier:
        y: pgd.Col[int]

    class _PlainSpecCarrier:
        y = pgd.col()

    for bad_base in (_PlainColCarrier, _PlainSpecCarrier):
        with pytest.raises(pgd.errors.SchemaLintError, match="declares columns but is not a Shape"):
            type("_BadBaseShape", (bad_base, pgd.Shape), {"__annotations__": {"x": pgd.Col[int]}})

    class _InhA(pgd.Shape, abstract=True):
        a: pgd.Col[int]

    class _InhA2(pgd.Shape, abstract=True):
        a: pgd.Col[int]

    class _InhSub(_InhA, abstract=True):
        b: pgd.Col[int]

    class DiamondShape(_InhSub, _InhA2):
        a: pgd.Col[int]

    assert pgm.ShapeInfo.of(DiamondShape).column_order == ("a", "b")

    class _InhB(pgd.Shape, abstract=True):
        a: pgd.Col[str]

    with pytest.raises(pgd.errors.SchemaLintError, match="conflicting inherited Shape column"):
        type("CombinedConflict", (_InhA, _InhB), {})

    for cls_name, ns, pat in (
        ("EmptyShape", {}, "at least one"),
        ("UnannSpec", {"x": pgd.col()}, r"requires a `pgd\.Col\[T\]`"),
        ("BareType", {"__annotations__": {"x": int}}, r"must be annotated with `pgd\.Col\[T\]`"),
        ("DunderCol", {"__annotations__": {"__bad__": pgd.Col[int]}}, "starting with '__'"),
        ("Mangled", {"__annotations__": {"_Mangled__secret": pgd.Col[int]}}, "starting with '__'"),
        ("SysCol", {"__annotations__": {"xmin": pgd.Col[int]}}, "system column name"),
        ("_BadShapeIdent", {"__annotations__": {"x": pgd.Col[int]}}, "Invalid PostgreSQL shape"),
    ):
        with pytest.raises(pgd.errors.SchemaLintError, match=pat):
            type(cls_name, (pgd.Shape,), ns)

    for bad_spec, pat in (
        (pgd.pk(), "no primary key"),
        (pgd.fk(Guest, on_delete=pgd.enums.OnDelete.CASCADE), "cannot declare foreign keys"),
        (pgd.col(unique=True), "unique constraints or indexes"),
        (pgd.generated(), "partition keys, generated columns"),
        (pgd.created_at(), "server-managed table field"),
        (pgd.col(default=1), "cannot declare default values"),
        (1, "cannot declare default values"),
    ):
        ann = pgd.Col[datetime] if pat.startswith("server-managed") else pgd.Col[int]
        with pytest.raises(pgd.errors.SchemaLintError, match=pat):
            type("BadSpecShape", (pgd.Shape,), {"__annotations__": {"x": ann}, "x": bad_spec})

    class AnnotatedOuterShape(pgd.Shape):
        __doc_meta__: str
        code: Annotated[pgd.Col[str], "doc"]

    assert pgm.ShapeInfo.of(AnnotatedOuterShape).column_order == ("code",)


@pytest.mark.unit
def test_expr_render_ctx_scope_for_shapes_and_shadowing() -> None:
    other = PerGroup.alias("other_group")
    cte_pg = pgd.cte(PerGroup, _guest_group_query())
    lat_pg = pgd.lateral(_guest_group_query(), other)
    u_src = pgd.unnest(v=[1, 2])

    scope = pgm.table_scope_for(Guest, StageGuestFeed, PerGroup, other, cte_pg, lat_pg, u_src)
    assert scope == {
        "guest": "desk",
        "stage_guest_feed": None,
        "per_group": None,
        "other_group": None,
        "u": None,
    }
    with pytest.raises(TypeError, match="Cannot add abstract Shape"):
        pgm.scope_entry_of(BaseCountShape)
    with pytest.raises(TypeError, match="Unsupported table-scope source"):
        pgm.scope_entry_of(42)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="does not support via="):
        pgd.select(Guest).join(u_src, via=Guest.guest_id)
    with pytest.raises(pgd.errors.QueryBuildError, match="requires on=<predicate> or CROSS JOIN"):
        pgd.select(Guest).join(u_src)

    ctx = pgm.ExprRenderCtx(mode=pgm.RenderMode(inline_literals=True), qualify_cols=True)
    prev0 = ctx.push_sources_scope(SameNameA.SharedRow)
    assert prev0 is None
    assert ctx.render_expr(SameNameA.SharedRow.shared_row_id == 1) == "shared_row.shared_row_id = 1"
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Column 'per_group\.n' belongs"):
        ctx.render_expr(PerGroup.n > 1)
    prev1 = ctx.push_sources_scope(PerGroup)
    assert ctx.render_expr(PerGroup.n > 1) == "per_group.n > 1"
    ctx.table_scope = prev1

    class SharedRow(pgd.Shape):
        shared_row_id: pgd.Col[int]

    prev2 = ctx.push_sources_scope(SharedRow)
    assert ctx.render_expr(SharedRow.shared_row_id == 7) == "shared_row.shared_row_id = 7"
    with pytest.raises(pgd.errors.QueryBuildError, match=r"is hidden by 'shared_row'"):
        ctx.render_expr(SameNameA.SharedRow.shared_row_id == 1)
    ctx.table_scope = prev2


@pytest.mark.unit
def test_cte_recursive_lateral_and_func_compilation_with_shape_and_alias() -> None:
    inner_q = _guest_group_query()
    per_group = pgd.cte(PerGroup, inner_q)
    q = (
        pgd.select(per_group)
        .columns(PerGroup.grp, PerGroup.n, PerGroup.top)
        .where(PerGroup.n > 1)
        .order_by(PerGroup.n.desc())
    )
    compiled = pgd.compile(q)
    assert "WITH per_group AS (" in compiled.sql
    assert "SELECT grp, n, top\nFROM per_group\nWHERE n > $1\nORDER BY n DESC" in compiled.sql
    assert compiled.params == (1,)

    other = PerGroup.alias("other")
    c_other = pgd.cte(other, pgd.select(per_group).columns(PerGroup.grp, PerGroup.n, PerGroup.top))
    joined = (
        pgd.select(per_group)
        .join(c_other, on=PerGroup.grp == other.grp)
        .columns(PerGroup.grp, PerGroup.n, c_other[PerGroup.top])
    )
    c_joined = pgd.compile(joined)
    assert "WITH per_group AS (" in c_joined.sql
    assert "other AS (" in c_joined.sql
    assert "JOIN other ON per_group.grp = other.grp" in c_joined.sql
    assert (
        "SELECT grp, n, top\nFROM per_group"
        in pgd.compile(pgd.select(per_group).into(GroupStatsDto)).sql
    )
    assert (
        pgd.union_all(pgd.select(per_group), pgd.select(per_group)).into(GroupStatsDto).into_target
    )

    # Recursive CTE with Shape
    class RegionTree(pgd.Shape):
        region_id: pgd.Col[int]
        depth: pgd.Col[int]

    tree = pgd.recursive_cte(
        RegionTree,
        base=pgd.select(Region)
        .columns(Region.region_id, pgd.lit(0).alias("depth"))
        .where(Region.parent_region_id.is_null()),
        step=lambda r: (
            pgd.select(Region)
            .join_cte(r, Region.parent_region_id, RegionTree.region_id)
            .columns(Region.region_id, (RegionTree.depth + 1).alias("depth"))
        ),
    )
    rec_sql = pgd.compile(pgd.select(tree).columns(RegionTree.region_id, RegionTree.depth)).sql
    assert "WITH RECURSIVE region_tree AS (" in rec_sql
    assert "region_tree.depth + $2 AS depth" in rec_sql

    # Writable CTE with Shape
    class DeletedGuestShape(pgd.Shape):
        guest_id: pgd.Col[int]
        phone: pgd.Col[str | None]

    w_del = pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest.guest_id, Guest.phone)
    w_cte = pgd.cte(DeletedGuestShape, w_del)
    w_sel = pgd.select(w_cte).columns(DeletedGuestShape.guest_id, DeletedGuestShape.phone)
    assert "WITH deleted_guest_shape AS (" in pgd.compile(pgd.with_(w_cte, query=w_sel)).sql

    # Lateral subquery with Shape (and .col / [...] validation on shape-backed LateralSource)
    lat = pgd.lateral(inner_q.where(Guest.country == Dormitory.country), PerGroup)
    lat_sql = pgd.compile(
        pgd.select(Dormitory).join_lateral(lat).columns(Dormitory.code, PerGroup.n, PerGroup.top)
    ).sql
    assert "LEFT JOIN LATERAL (" in lat_sql
    assert ") AS per_group ON TRUE" in lat_sql
    assert (lat[PerGroup.n].name, lat.col("top", int).name) == ("n", "top")
    for pat, bad_lat_fn in (
        ("Unknown column 'bogus'", lambda: lat.col("bogus")),
        ("not projected by LATERAL", lambda: lat[Guest.email]),
        ("incompatible with key type", lambda: lat[Guest.guest_id.alias("grp")]),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=pat):
            bad_lat_fn()

    # select_from_func with Shape, trailing ord, and .into()
    class UnnestWord(pgd.Shape):
        word: pgd.Col[str]
        ord: pgd.Col[int]

    @dataclass(frozen=True, slots=True)
    class WordPosDto:
        word: str
        ord: int

    fn_sel = pgd.select_from_func(
        pgd.func("unnest", pgd.lit(["a", "b"], pg_type=list[str])),
        UnnestWord,
        with_ordinality=True,
    )
    assert pgd.compile(fn_sel).sql == (
        "SELECT unnest_word.word, unnest_word.ord\n"
        "FROM unnest($1) WITH ORDINALITY AS unnest_word(word, ord)"
    )
    assert "SELECT unnest_word.word, unnest_word.ord" in pgd.compile(fn_sel.into(WordPosDto)).sql
    cov_shape = inspect_coverage(fn_sel.where(UnnestWord.ord >= 2))
    assert "WITH ORDINALITY AS unnest_word(word, ord)" in (cov_shape.probe_sql or "")
    assert [b.outcome for b in cov_shape.branches] == ["true", "false"]
    fn_cols = pgd.select_from_func(
        pgd.func("unnest", pgd.lit(["a", "b"], pg_type=list[str])),
        alias="u_cols",
        columns=[("val", str)],
        with_ordinality=True,
    )
    cov_cols = inspect_coverage(fn_cols.where(fn_cols.col("ord", int) >= 2))
    assert "WITH ORDINALITY AS u_cols(val, ord)" in (cov_cols.probe_sql or "")
    assert [b.outcome for b in cov_cols.branches] == ["true", "false"]
    c_fn_ord = pgd.cte("c_fn_ord", fn_cols.columns(fn_cols.col("ord", int)))
    c_ord_q = (
        pgd.select(c_fn_ord).columns(c_fn_ord.col("ord", int)).where(c_fn_ord.col("ord", int) > 0)
    )
    assert [b.outcome for b in inspect_coverage(c_ord_q).branches] == ["true", "false"]

    # Merge WHEN NOT MATCHED BY SOURCE forbids referencing Shape CTE source column
    class MergeGuestSrc(pgd.Shape):
        email: pgd.Col[str]
        peanut_points: pgd.Col[int]

    m_cte = pgd.cte(MergeGuestSrc, pgd.select(Guest).columns(Guest.email, Guest.peanut_points))
    with pytest.raises(pgd.errors.QueryBuildError, match="when_not_matched_by_source_update"):
        pgd.merge(Guest).using(m_cte).on(
            (Guest.email, MergeGuestSrc.email)
        ).when_not_matched_by_source_update(
            Guest.peanut_points.to(MergeGuestSrc.peanut_points), where=Guest.peanut_points > 0
        )


@pytest.mark.unit
def test_shape_build_time_name_type_and_argument_validation() -> None:
    q_base = _guest_group_query()

    # Wrong type + missing column + extra column reported together
    class WrongShape(pgd.Shape):
        grp: pgd.Col[int]
        total: pgd.Col[int]

    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=(
            r"WrongShape does not match CTE 'wrong_shape': "
            r"grp: int8, but the query returns text; "
            r"total: int8, but the query returns no such column; "
            r"n: returned by query \(int8\), but not declared on WrongShape; "
            r"top: returned by query \(int8\), but not declared on WrongShape"
        ),
    ):
        pgd.cte(WrongShape, q_base)

    # Unnamed expression in query
    class CountOnly(pgd.Shape):
        n: pgd.Col[int]

    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"column #1 \(int8\) has no name \(add \.alias\(\.\.\.\)\)",
    ):
        pgd.cte(CountOnly, pgd.select(Guest).columns(pgd.fn.count()))

    # Compatible integer / string / numeric families pass cleanly
    class CompatShape(pgd.Shape):
        country: pgd.Col[str]
        floor: pgd.Col[int]
        rate: pgd.Col[float]

    c_compat = pgd.cte(
        CompatShape,
        pgd.select(Dormitory)
        .join(Room)
        .join(DoorEvent, on=DoorEvent.room_id == Room.room_id)
        .columns(Dormitory.country, Room.floor, DoorEvent.weight_kg.alias("rate")),
    )
    assert c_compat.name == "compat_shape"

    # Entrypoint argument guardrails
    with pytest.raises(pgd.errors.QueryBuildError, match=r"concrete pgd\.Shape"):
        pgd.cte(BaseCountShape, pgd.select(Guest).columns(pgd.fn.count().alias("n")))
    with pytest.raises(pgd.errors.QueryBuildError, match="cannot specify columns="):
        pgd.cte(CountOnly, pgd.select(Guest).columns(pgd.fn.count().alias("n")), columns=("n",))
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty CTE name"):
        pgd.cte("  ", q_base)

    # Recursive CTE step mismatch caught even when base matches
    with pytest.raises(
        pgd.errors.QueryBuildError, match="CountOnly does not match recursive CTE step"
    ):
        pgd.recursive_cte(
            CountOnly,
            base=pgd.select(Guest).columns(Guest.guest_id.alias("n")),
            step=lambda _r: pgd.select(Guest).columns(Guest.email.alias("n")),
        )

    # Lateral & select_from_func argument and return-type guardrails
    with pytest.raises(TypeError, match="lateral\\(\\) requires a Select"):
        pgd.lateral("bad", PerGroup)  # ty: ignore[invalid-argument-type]
    fn_unnest = pgd.func("unnest", pgd.lit(["a"], pg_type=list[str]))
    fn_gs_int = pgd.func("generate_series", 1, 3, returns=int)

    class BadOrdFirst(pgd.Shape):
        ord: pgd.Col[int]
        val: pgd.Col[str]

    class BadOrdNullable(pgd.Shape):
        val: pgd.Col[str]
        ord: pgd.Col[int | None]

    class StrValShape(pgd.Shape):
        val: pgd.Col[str]

    for pat, bad_q_fn in (
        ("cannot specify alias=", lambda: pgd.lateral(q_base, PerGroup, alias="x")),  # ty: ignore[no-matching-overload]
        (r"requires a pgd\.Shape or non-empty", lambda: pgd.lateral(q_base)),  # ty: ignore[no-matching-overload]
        (
            r"concrete pgd\.Shape",
            lambda: pgd.lateral(
                pgd.select(Guest).columns(pgd.fn.count().alias("n")), BaseCountShape
            ),
        ),
        (r"concrete pgd\.Shape", lambda: pgd.select_from_func(fn_gs_int, BaseCountShape)),
        ("cannot specify alias=", lambda: pgd.select_from_func(fn_gs_int, CountOnly, alias="g")),  # ty: ignore[no-matching-overload]
        (
            "trailing column",
            lambda: pgd.select_from_func(fn_unnest, BadOrdFirst, with_ordinality=True),
        ),
        (
            "non-nullable Col\\[int\\]",
            lambda: pgd.select_from_func(fn_unnest, BadOrdNullable, with_ordinality=True),
        ),
        (
            r"StrValShape does not match function.*returns int8",
            lambda: pgd.select_from_func(fn_gs_int, StrValShape),
        ),
        ("declares 3 output column", lambda: pgd.select_from_func(fn_gs_int, PerGroup)),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=pat):
            bad_q_fn()
    assert pgd.select_from_func(pgd.func("generate_series", 1, 3, returns=int), CountOnly)


@pytest.mark.unit
def test_shape_build_time_nullability_validation_exhaustive() -> None:
    class StrictInt(pgd.Shape):
        v: pgd.Col[int]

    class NullableInt(pgd.Shape):
        v: pgd.Col[int | None]

    class StrictStr(pgd.Shape):
        v: pgd.Col[str]

    class NullableStr(pgd.Shape):
        v: pgd.Col[str | None]

    # 1. Nullable aggregates, windows, joins, grouping sets, literals, params, and expressions
    for bad_int_q in (
        pgd.select(Guest).columns(pgd.fn.max(Guest.peanut_points).alias("v")),
        pgd.select(Guest).columns(
            pgd.fn.lag(Guest.peanut_points).over(order_by=Guest.guest_id).alias("v")
        ),
        pgd.select(Guest).columns(
            pgd.fn.nth_value(Guest.peanut_points, 2).over(order_by=Guest.guest_id).alias("v")
        ),
        pgd.select(Dormitory).left_join(Room).columns(Room.floor.alias("v")),
        pgd.select(Guest)
        .columns(Guest.guest_id.alias("v"))
        .group_by(pgd.fn.rollup(Guest.guest_id)),
        pgd.select(Guest)
        .columns(Guest.guest_id.alias("v"))
        .group_by(pgd.fn.grouping_sets([Guest.guest_id], ())),
        pgd.select_expr(pgd.lit(None, pg_type=int).alias("v")),
        pgd.select_expr(pgd.cast(pgd.setting("app.tid", int).current(), int).alias("v")),
        pgd.select(Guest).columns(
            pgd.subquery(pgd.select(Room).columns(Room.floor).limit(1)).alias("v")
        ),
        pgd.select(Guest).columns(
            pgd.case((Guest.peanut_points > 0, Guest.peanut_points)).alias("v")
        ),
        pgd.select(Guest).columns(
            (Guest.peanut_points + pgd.fn.nullif(Guest.peanut_points, 0)).alias("v")
        ),
        pgd.union_all(
            pgd.select(Guest).columns(Guest.peanut_points.alias("v")),
            pgd.select_expr(pgd.lit(None, pg_type=int).alias("v")),
        ),
        pgd.intersect(
            pgd.select_expr(pgd.lit(None, pg_type=int).alias("v")),
            pgd.select_expr(pgd.lit(None, pg_type=int).alias("v")),
        ),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match="can return NULL"):
            pgd.cte(StrictInt, bad_int_q)
        assert pgd.cte(NullableInt, bad_int_q).name == "nullable_int"

    for bad_str_q in (
        pgd.select(Guest).columns(Guest.phone.alias("v")),
        pgd.select(Room).columns(Room.amenities[1].alias("v")),
        pgd.select_expr(pgd.fn.current_schema().alias("v")),
        pgd.select_expr(pgd.setting("app.tid", str).current().alias("v")),
        pgd.select_expr(
            pgd.fn.coalesce(pgd.lit(None, pg_type=str), pgd.lit(None, pg_type=str)).alias("v")
        ),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match="can return NULL"):
            pgd.cte(StrictStr, bad_str_q)
        assert pgd.cte(NullableStr, bad_str_q).name == "nullable_str"

    # Range lower() / upper() can return NULL on unbounded ranges
    class StrictDate(pgd.Shape):
        v: pgd.Col[date]

    with pytest.raises(pgd.errors.QueryBuildError, match="can return NULL"):
        pgd.cte(
            StrictDate,
            pgd.select(Rate).columns(pgd.func("lower", Rate.valid_during, returns=date).alias("v")),
        )

    # 2. Provably NOT NULL & indeterminate custom functions succeed on Strict shapes
    q_pts = pgd.select(Guest).columns(Guest.peanut_points.alias("v"))
    q_gid = pgd.select(Guest).columns(Guest.guest_id.alias("v"))
    q_unk = pgd.select(Guest).columns(pgd.func("unk_i", Guest.guest_id, returns=int).alias("v"))
    q_nil = pgd.select_expr(pgd.lit(None, pg_type=int).alias("v"))
    gs2 = pgd.select_from_func(pgd.func("generate_series", 1, 2), alias="gs2")
    for ok_int_q in (
        pgd.select(Guest).columns(pgd.fn.count().filter(Guest.peanut_points > 0).alias("v")),
        pgd.select(Guest).columns(
            pgd.fn.lag(Guest.peanut_points, 1, 0).over(order_by=Guest.guest_id).alias("v")
        ),
        pgd.select(Guest).columns(pgd.fn.ntile(4).over(order_by=Guest.guest_id).alias("v")),
        pgd.select(Guest).columns(pgd.fn.row_number().over(order_by=Guest.guest_id).alias("v")),
        pgd.select(Guest).columns(
            pgd.case((Guest.peanut_points > 0, Guest.peanut_points), else_=pgd.lit(0)).alias("v")
        ),
        q_unk,
        pgd.union_all(q_pts, q_gid),
        pgd.union_all(q_unk, q_gid),
        pgd.intersect(q_pts, q_nil),
        pgd.intersect(q_unk, q_nil),
        pgd.except_(q_pts, q_nil),
        pgd.select_from_func(pgd.func("generate_series", 1, 2), alias="gs", columns=[("v", int)]),
        gs2.columns(gs2.col("v", int)),
    ):
        assert pgd.cte(StrictInt, ok_int_q).name == "strict_int"

    # Boolean IN / NOT IN subquery, array_remove, ts_headline, CURRENT_USER, array slice, default=[]
    class StrictBool(pgd.Shape):
        v: pgd.Col[bool]

    sub_ids = pgd.select(Room).columns(Room.room_id)
    for ok_bool_q in (
        pgd.select(Guest).columns(pgd.in_subquery(Guest.guest_id, sub_ids).alias("v")),
        pgd.select(Guest).columns(pgd.not_in_subquery(Guest.guest_id, sub_ids).alias("v")),
        pgd.select(Guest).columns(Guest.phone.is_null().alias("v")),
    ):
        assert pgd.cte(StrictBool, ok_bool_q).name == "strict_bool"
    null_not_in = pgd.select(Guest).columns(
        pgd.not_in_subquery(pgd.lit(None, pg_type=int), sub_ids).alias("v")
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="can return NULL"):
        pgd.cte(StrictBool, null_not_in)

    class StrictStrArr(pgd.Shape):
        v: pgd.Col[list[str]]

    for ok_arr_q in (
        pgd.select(Room).columns(Room.amenities[1:2].alias("v")),
        pgd.select(Room).columns(Room.amenities.array_remove("old").alias("v")),
        pgd.select(Guest).columns(pgd.fn.array_agg(Guest.first_name, default=[]).alias("v")),
    ):
        assert pgd.cte(StrictStrArr, ok_arr_q).name == "strict_str_arr"

    q_ts = pgd.fn.plainto_tsquery("spa", config="english")
    hl_q = pgd.select(GuestReview).columns(
        pgd.fn.ts_headline(GuestReview.body, q_ts, config="english").alias("v")
    )
    assert pgd.cte(StrictStr, hl_q).name == "strict_str"
    assert pgd.cte(StrictStr, pgd.select_expr(pgd.fn.current_user().alias("v"))).name == (
        "strict_str"
    )

    # 3. Chained CTEs, WithQuery, UnnestSource, FuncSource, ASOF/KNN outer joins, WriteCte
    u_with_null = pgd.unnest(v=(int, [1, None]), with_ordinality=False)
    assert pgd.cte(StrictInt, pgd.select(pgd.unnest(v=[1, 2], with_ordinality=False))).name == (
        "strict_int"
    )
    fn_nullable = pgd.select_from_func(pgd.func("generate_series", 1, 2), NullableInt)
    c_null_src = pgd.cte(
        NullableInt, pgd.select(Guest).columns(pgd.fn.max(Guest.guest_id).alias("v"))
    )
    c_opt_param = pgd.cte(
        "opt_param_cte", pgd.select_expr(pgd.param("opt_v", int | None)), columns=("v",)
    )
    c_req_param = pgd.cte("req_param_cte", pgd.select_expr(pgd.param("req_v", int)), columns=("v",))
    assert pgd.cte(StrictInt, pgd.select(c_req_param)).name == "strict_int"
    on_ts = (Booking.created_at, DoorEvent.scanned_at)
    q_asof = (
        pgd.select(Booking)
        .asof_join(
            DoorEvent, on_at=on_ts, direction=AsofDirection.BACKWARD, kind=LateralJoinKind.LEFT
        )
        .columns(DoorEvent.door_event_id.alias("v"))
    )
    q_knn = (
        pgd.select(Booking)
        .knn_join(DoorEvent, on_at=on_ts, k=1, kind=LateralJoinKind.LEFT)
        .columns(DoorEvent.door_event_id.alias("v"))
    )
    c_strict = pgd.cte(StrictInt, pgd.select(Guest).columns(Guest.guest_id.alias("v")))
    q_lj_cte = (
        pgd.select(Dormitory)
        .join(c_strict, kind=JoinKind.LEFT, on=Dormitory.dormitory_id == StrictInt.v)
        .columns(StrictInt.v)
    )
    lat_strict = pgd.lateral(
        pgd.select(Guest)
        .columns(Guest.guest_id.alias("v"))
        .limit(1, allow_unordered=True, reason="test"),
        StrictInt,
    )
    g_ins = Guest(email="a@dorm.test", first_name="A", last_name="B")
    for nullable_src_q in (
        pgd.select(u_with_null),
        fn_nullable,
        pgd.select(c_opt_param),
        q_asof,
        q_knn,
        q_lj_cte,
        pgd.select(Dormitory).join_lateral(lat_strict).columns(StrictInt.v),
        pgd.insert(g_ins).returning(pgd.old(Guest.guest_id).alias("v")),
        pgd.delete(Guest).where(Guest.guest_id == 1).returning(pgd.new(Guest.guest_id).alias("v")),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match="can return NULL"):
            pgd.cte(StrictInt, nullable_src_q)
    w_null_q = pgd.with_(c_null_src, query=pgd.select(c_null_src).columns(c_null_src.col("v", int)))
    with pytest.raises(pgd.errors.QueryBuildError, match="can return NULL"):
        pgd.lateral(w_null_q, StrictInt)
    upd_old = (
        pgd.update(Guest)
        .set(peanut_points=1)
        .where(Guest.guest_id == 1)
        .returning(pgd.old(Guest.peanut_points).alias("v"))
    )
    assert pgd.cte(StrictInt, upd_old).name == "strict_int"
    m_act = (
        pgd.merge(Guest)
        .using_rows([g_ins])
        .on(Guest.email)
        .when_matched_update(peanut_points=pgd.lit(1))
        .returning(pgd.fn.merge_action().alias("v"))
    )
    assert pgd.cte(StrictStr, m_act).name == "strict_str"

    class NoteDataOnly(pgd.Shape):
        front_desk_note_id: pgd.Col[int]

    del_note = pgd.delete(FrontDeskNote).where(FrontDeskNote.front_desk_note_id == 1)
    with pytest.raises(pgd.errors.QueryBuildError, match="xmin: returned by query"):
        pgd.cte(NoteDataOnly, del_note.returning(FrontDeskNote))

    class StrictRegionFull(pgd.Shape):
        region_id: pgd.Col[int]
        code: pgd.Col[str]
        name: pgd.Col[str]
        parent_region_id: pgd.Col[int | None]

    with pytest.raises(pgd.errors.QueryBuildError, match="region_id: declared non-nullable"):
        pgd.cte(StrictRegionFull, pgd.select(Region).group_by(pgd.fn.rollup(Region.region_id)))
    with pytest.raises(pgd.errors.QueryBuildError, match="region_id: declared non-nullable"):
        pgd.cte(
            StrictRegionFull,
            pgd.select(Region)
            .columns(Region.region_id, Region.code, Region.name, Region.parent_region_id)
            .group_by(pgd.fn.rollup(Region.region_id)),
        )
    del_guest = pgd.delete(Guest).where(Guest.guest_id == 1)
    proj_mod = importlib.import_module("pgdorm.query._ast._proj_infer")
    setop_mod = importlib.import_module("pgdorm.query._ast._setop_cte")
    src_mod = importlib.import_module("pgdorm.query._ast._sources")
    assert setop_mod.infer_query_nullability(del_guest) == []
    gs_raw = pgd.select_from_func(pgd.func("generate_series", 1, 2), alias="gs_raw")
    assert pgd.cte("empty_ret", gs_raw, columns=("v",))._projected_cols == {"v": "text"}
    u_dto = pgd.unnest(grp=["a"], n=[1], top=[2], with_ordinality=False)
    assert pgd.union_all(pgd.select(u_dto), pgd.select(u_dto)).into(GroupStatsDto).into_target
    assert src_mod.iter_expr_nodes(pgd.fn.grouping_sets([Guest.guest_id], ())) != ()
    assert proj_mod.item_source_col("x") is None
    e_inner = pgm.Expr(Guest.email.node)
    assert not proj_mod.item_source_col(
        pgm.NamedExpr(Guest.email.node, name="e", source_col=e_inner)
    )
