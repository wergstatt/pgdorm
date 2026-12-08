from dataclasses import dataclass
from enum import Enum

from pgdorm.enums import (
    IndexMethod,
    IndexOrder,
    OnDelete,
    UniqueNulls,
    _require_enum,
    _require_opt_enum,
)
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._defaults import (
    DiscriminatorSpec,
    validate_fk_deferrable,
)
from pgdorm.model._expr import Expr, ExprBase
from pgdorm.model._expr_ops import OrderSpec, ValueExpr
from pgdorm.model._ir_specs import (
    PartitionBy,
)
from pgdorm.model._types import PgValue, SchemaLintError, validate_qual_ident

type ColRefArg = ColBase


def _set_attrs(obj: object, **attrs: object) -> None:
    for k, v in attrs.items():
        object.__setattr__(obj, k, v)


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyWhere:
    """Migrate-only wrapper for legacy PostgreSQL partial-index predicates (`pgm.legacy_where`)."""

    expr_sql: str


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyIndexExpr:
    """Migrate-only wrapper for legacy PostgreSQL functional index expressions."""

    expr_sql: str
    order: IndexOrder = IndexOrder.ASC

    def _ordered(self, *, desc: bool, nulls_first: bool, nulls_last: bool) -> LegacyIndexExpr:
        order = canonical_index_order(desc=desc, nulls_first=nulls_first, nulls_last=nulls_last)
        return LegacyIndexExpr(expr_sql=self.expr_sql, order=order)

    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> LegacyIndexExpr:
        return self._ordered(desc=False, nulls_first=nulls_first, nulls_last=nulls_last)

    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> LegacyIndexExpr:
        return self._ordered(desc=True, nulls_first=nulls_first, nulls_last=nulls_last)


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexOrder:
    col_ref: ColRefArg
    desc: bool = False
    nulls_first: bool = False
    nulls_last: bool = False


type IndexColArg = ColRefArg | _IndexOrder | OrderSpec | ExprBase | LegacyIndexExpr


def canonical_index_order(*, desc: bool, nulls_first: bool, nulls_last: bool) -> IndexOrder:
    if nulls_first and nulls_last:
        raise ValueError("Index column cannot specify both nulls_first=True and nulls_last=True.")
    if desc:
        return IndexOrder.DESC_NULLS_LAST if nulls_last else IndexOrder.DESC
    return IndexOrder.ASC_NULLS_FIRST if nulls_first else IndexOrder.ASC


@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    """Declarative table-level index (B-tree/GIN/GiST/BRIN/Hash, expressions, opclass, `where=`)."""

    col_refs: tuple[IndexColArg, ...]
    unique: bool = False
    nulls: UniqueNulls | None = None
    where_sql: str | None = None
    using: IndexMethod = IndexMethod.BTREE
    opclass: str | None = None

    def __init__(
        self,
        first: IndexColArg,
        *rest: IndexColArg,
        unique: bool = False,
        nulls: UniqueNulls | None = None,
        where: Expr[bool] | LegacyWhere | None = None,
        using: IndexMethod = IndexMethod.BTREE,
        opclass: str | None = None,
    ) -> None:
        _require_opt_enum(nulls, UniqueNulls, param="nulls")
        _require_enum(using, IndexMethod, param="using")
        match where:
            case None:
                where_sql: str | None = None
            case LegacyWhere(expr_sql=sql):
                where_sql = sql
            case ExprBase():
                where_sql = where._rust.to_ddl_sql()
            case _:
                raise TypeError(
                    "pg.Index(..., where=...) expects a typed pg.Expr[bool], "
                    f"got {type(where).__name__}."
                )
        _set_attrs(
            self,
            col_refs=(first, *rest),
            unique=unique,
            nulls=nulls,
            where_sql=where_sql,
            using=using,
            opclass=validate_qual_ident("opclass", opclass) if opclass is not None else None,
        )

    @staticmethod
    def asc(col: ColRefArg, *, nulls_first: bool = False, nulls_last: bool = False) -> _IndexOrder:
        return _IndexOrder(col_ref=col, desc=False, nulls_first=nulls_first, nulls_last=nulls_last)

    @staticmethod
    def desc(col: ColRefArg, *, nulls_first: bool = False, nulls_last: bool = False) -> _IndexOrder:
        return _IndexOrder(col_ref=col, desc=True, nulls_first=nulls_first, nulls_last=nulls_last)


@dataclass(frozen=True, kw_only=True, slots=True)
class Check:
    expr_sql: str
    enforced: bool = True

    def __init__(self, predicate: Expr[bool], *, enforced: bool = True) -> None:
        if not isinstance(predicate, ExprBase):
            raise TypeError(
                f"pg.Check(...) expects a typed pg.Expr[bool] predicate, got "
                f"{type(predicate).__name__}. Use `@classmethod def __constraints__(cls)` with "
                "column expressions such as `pg.Check(cls.retries >= 0)`."
            )
        object.__setattr__(self, "expr_sql", predicate._rust.to_ddl_sql())
        object.__setattr__(self, "enforced", enforced)


def make_legacy_check(expr_sql: str, *, enforced: bool = True) -> Check:
    """Internal helper for `pgdorm.migrate.legacy_check` (never exposed on root `pg`)."""
    stripped = expr_sql.strip()
    if not stripped:
        raise ValueError("pgm.legacy_check(...) requires a non-empty SQL predicate")
    inst = object.__new__(Check)
    object.__setattr__(inst, "expr_sql", stripped)
    object.__setattr__(inst, "enforced", enforced)
    return inst


@dataclass(frozen=True, kw_only=True, slots=True)
class Generated:
    """Typed expression binding for a `pg.generated()` column inside `__generated__(cls)`."""

    col: ColBase
    expr_sql: str

    def __init__[T: PgValue](self, col: Col[T], expr: ValueExpr[T]) -> None:
        if not isinstance(col, ColBase):
            raise TypeError(
                f"pg.Generated(col, expr) expects a Col descriptor, got {type(col).__name__}"
            )
        match expr:
            case ColBase():
                sql = expr._rust_col().to_ddl_sql()
            case ExprBase():
                sql = expr._rust.to_ddl_sql()
            case _:
                raise TypeError(
                    f"pg.Generated(col, expr) expects a typed pg.Expr or Col, got "
                    f"{type(expr).__name__}"
                )
        object.__setattr__(self, "col", col)
        object.__setattr__(self, "expr_sql", sql)


def make_legacy_generated(col: ColBase, expr_sql: str) -> Generated:
    """Internal helper for `pgdorm.migrate.legacy_generated` (never exposed on root `pg`)."""
    if not isinstance(col, ColBase):
        raise TypeError(
            "pgm.legacy_generated(col, expr_sql) expects a Col descriptor, "
            f"got {type(col).__name__}"
        )
    stripped = expr_sql.strip()
    if not stripped:
        raise ValueError("pgm.legacy_generated(...) requires a non-empty SQL expression")
    inst = object.__new__(Generated)
    object.__setattr__(inst, "col", col)
    object.__setattr__(inst, "expr_sql", stripped)
    return inst


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNull:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, *cols: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKey:
    local_refs: tuple[ColRefArg, ...]
    ref_cols: tuple[ColRefArg, ...]
    on_delete: OnDelete | SetNull
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True

    def __init__(
        self,
        local_refs: tuple[ColRefArg, ...],
        ref_cols: tuple[ColRefArg, ...],
        *,
        on_delete: OnDelete | SetNull,
        auto_index: bool = True,
        deferrable: bool = False,
        initially_deferred: bool = False,
        enforced: bool = True,
    ) -> None:
        if not isinstance(on_delete, SetNull):
            _require_enum(on_delete, OnDelete, param="on_delete")
        validate_fk_deferrable(None, deferrable=deferrable, initially_deferred=initially_deferred)
        _set_attrs(
            self,
            local_refs=local_refs,
            ref_cols=ref_cols,
            on_delete=on_delete,
            auto_index=auto_index,
            deferrable=deferrable,
            initially_deferred=initially_deferred,
            enforced=enforced,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _ColRefsConstraint:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class PrimaryKey(_ColRefsConstraint):
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class Unique(_ColRefsConstraint):
    nulls: UniqueNulls | None = None

    def __init__(
        self, first: ColRefArg, *rest: ColRefArg, nulls: UniqueNulls | None = None
    ) -> None:
        _require_opt_enum(nulls, UniqueNulls, param="nulls")
        super().__init__(first, *rest)
        object.__setattr__(self, "nulls", nulls)


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalPrimaryKey(_ColRefsConstraint):
    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        if not rest:
            raise SchemaLintError(
                "TemporalPrimaryKey requires at least one key column plus a range column."
            )
        super().__init__(first, *rest)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class TemporalUnique(_ColRefsConstraint):
    pass


type TableConstraint = (
    PrimaryKey
    | Unique
    | Index
    | Check
    | ForeignKey
    | TemporalPrimaryKey
    | TemporalUnique
    | PartitionBy
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PlainInheritance:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class DiscriminatedRootInfo:
    discriminator_col: str
    discriminator_spec: DiscriminatorSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class StiVariantInfo[TableClsT]:
    root: TableClsT
    variant: Enum
    discriminator_col: str


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiDisjointSpec:
    variant: Enum
    discriminator_col: str
    discriminator_spec: DiscriminatorSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiSubtypeInfo[TableClsT]:
    parent: TableClsT
    pk_name: str
    disjoint: CtiDisjointSpec | None = None


type InheritanceInfo[TableClsT] = (
    PlainInheritance | DiscriminatedRootInfo | StiVariantInfo[TableClsT] | CtiSubtypeInfo[TableClsT]
)


PLAIN_INHERITANCE = PlainInheritance()


def fixed_variant[TableT](info: InheritanceInfo[TableT]) -> tuple[str, Enum] | None:
    """Return `(discriminator_col, variant)` if this table fixes a single variant."""
    match info:
        case StiVariantInfo(discriminator_col=d, variant=v):
            return (d, v)
        case CtiSubtypeInfo(disjoint=CtiDisjointSpec(discriminator_col=d, variant=v)):
            return (d, v)
        case _:
            return None
