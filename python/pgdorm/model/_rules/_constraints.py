"""Declarative table constraints (`Check`, `Unique`, `Index`, `Exclude`, `ForeignKey`, ...)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.enums import DeferMode, IndexMethod, IndexOrder, OnDelete, UniqueNulls
from pgdorm.model._expr import (
    BoolPredicate,
    ExprBase,
    ExprNode,
    IndexAccessMethod,
    InfixOp,
    InfixOpBase,
    OrderSpec,
    SchemaLintError,
    coerce_bool_predicate,
    format_storage_param_value,
    to_ddl_sql,
    validate_opclass,
    validate_pg_operator,
    validate_storage_param_key,
)
from pgdorm.model._fields import ColBase, SetNull
from pgdorm.model._rules._partitions import TableConstraint


class Check(TableConstraint):
    """Typed PostgreSQL `CHECK (...)` constraint."""

    __slots__ = ("enforced", "expr", "expr_sql", "name")
    expr: ExprNode
    expr_sql: str
    enforced: bool
    name: str | None

    def __init__(
        self,
        expr: BoolPredicate,
        *,
        enforced: bool = True,
        name: str | None = None,
    ) -> None:
        pred = coerce_bool_predicate(expr, context="pg.Check(...)")
        self.expr = pred._as_expr_node()
        self.expr_sql = to_ddl_sql(self.expr)
        self.enforced = bool(enforced)
        self.name = name

    def _dedup_key(self) -> tuple[object, ...]:
        return (Check, self.expr_sql, self.enforced, self.name)


class Unique(TableConstraint):
    """Typed PostgreSQL `UNIQUE (...)` table constraint."""

    __slots__ = ("col_refs", "name", "nulls")
    col_refs: tuple[ColBase, ...]
    nulls: UniqueNulls | None
    name: str | None

    def __init__(
        self,
        *cols: ColBase,
        nulls: UniqueNulls | None = None,
        name: str | None = None,
    ) -> None:
        if not cols:
            raise SchemaLintError("pg.Unique(...) requires at least one column.")
        for c in cols:
            if not isinstance(c, ColBase):
                raise TypeError(f"pg.Unique(...) expects Col descriptors, got {type(c).__name__}")
        if nulls is not None and not isinstance(nulls, UniqueNulls):
            raise TypeError(
                f"Unique nulls= must be UniqueNulls or None, got {type(nulls).__name__}"
            )
        self.col_refs = cols
        self.nulls = nulls
        self.name = name

    def _dedup_key(self) -> tuple[object, ...]:
        return (Unique, tuple((c.owner, c.name) for c in self.col_refs), self.nulls, self.name)


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexCol:
    """Single key entry inside `pg.Index(...)` carrying sort order and optional opclass."""

    target: ColBase | ExprBase
    order: IndexOrder = IndexOrder.ASC
    opclass: str | None = None


def _build_index_order(*, desc: bool, nulls_first: bool, nulls_last: bool) -> IndexOrder:
    if nulls_first and nulls_last:
        raise ValueError("Cannot specify both nulls_first=True and nulls_last=True")
    if desc:
        return IndexOrder.DESC_NULLS_LAST if nulls_last else IndexOrder.DESC
    return IndexOrder.ASC_NULLS_FIRST if nulls_first else IndexOrder.ASC


def _validate_index_key_refs(cols: tuple[ColBase | ExprBase | IndexCol, ...]) -> None:
    if not cols:
        raise SchemaLintError("pg.Index(...) requires at least one column or expression.")
    for item in cols:
        if isinstance(item, OrderSpec):
            raise SchemaLintError(
                "pg.Index(...) does not accept OrderSpec (.asc()/.desc()); "
                "use pg.Index.asc(...) / pg.Index.desc(...) instead."
            )
        if not isinstance(item, (ColBase, ExprBase, IndexCol)):
            raise TypeError(
                f"pg.Index(...) expects Col descriptors, Expr, or Index.col/asc/desc, "
                f"got {type(item).__name__}"
            )


def _validate_include_cols(include: Sequence[ColBase]) -> tuple[ColBase, ...]:
    if isinstance(include, (str, bytes, ColBase)) or not isinstance(include, Sequence):
        raise TypeError(
            f"pg.Index(..., include=...) expects a sequence of Col descriptors, "
            f"got {type(include).__name__}"
        )
    for item in include:
        if not isinstance(item, ColBase):
            raise TypeError(
                f"pg.Index(..., include=...) items must be Col descriptors, "
                f"got {type(item).__name__}"
            )
    return tuple(include)


def _validate_with_params(
    with_: Mapping[str, bool | int | float | str] | None,
) -> tuple[tuple[str, str], ...]:
    if with_ is None:
        return ()
    if not isinstance(with_, Mapping):
        raise TypeError(f"pg.Index(..., with_=...) expects a Mapping, got {type(with_).__name__}")
    return tuple(
        (validate_storage_param_key(k), format_storage_param_value(v)) for k, v in with_.items()
    )


def _index_ref_dedup_key(ref: ColBase | ExprBase | IndexCol) -> tuple[object, ...]:
    if isinstance(ref, IndexCol):
        t = ref.target
        t_key = ("col", t.owner, t.name) if isinstance(t, ColBase) else ("expr", t._as_expr_node())
        return ("ixcol", t_key, ref.order, ref.opclass)
    if isinstance(ref, ColBase):
        return ("col", ref.owner, ref.name)
    return ("expr", ref._as_expr_node())


class Index(TableConstraint):
    """Typed PostgreSQL `CREATE [UNIQUE] INDEX` declaration."""

    __slots__ = (
        "col_refs",
        "include_refs",
        "name",
        "nulls",
        "storage_params",
        "unique",
        "using",
        "where_expr",
        "where_sql",
    )
    col_refs: tuple[ColBase | ExprBase | IndexCol, ...]
    include_refs: tuple[ColBase, ...]
    unique: bool
    nulls: UniqueNulls | None
    using: IndexMethod | IndexAccessMethod
    where_expr: ExprNode | None
    where_sql: str | None
    storage_params: tuple[tuple[str, str], ...]
    name: str | None

    def __init__(
        self,
        *cols: ColBase | ExprBase | IndexCol,
        unique: bool | UniqueNulls = False,
        using: IndexMethod | IndexAccessMethod = IndexMethod.BTREE,
        where: BoolPredicate | None = None,
        include: Sequence[ColBase] = (),
        with_: Mapping[str, bool | int | float | str] | None = None,
        name: str | None = None,
    ) -> None:
        _validate_index_key_refs(cols)
        if isinstance(unique, bool):
            is_uq, nulls = unique, None
        elif isinstance(unique, UniqueNulls):
            is_uq, nulls = True, unique
        else:
            raise TypeError(
                f"Index unique= must be bool or UniqueNulls, got {type(unique).__name__}"
            )
        if not isinstance(using, (IndexMethod, IndexAccessMethod)):
            raise TypeError(
                f"Index using= must be IndexMethod or IndexAccessMethod, got {type(using).__name__}"
            )
        inc_tuple = _validate_include_cols(include)
        params_tuple = _validate_with_params(with_)
        w_node: ExprNode | None = None
        w_sql: str | None = None
        if where is not None:
            w_node = coerce_bool_predicate(
                where, context="pg.Index(..., where=...)"
            )._as_expr_node()
            w_sql = to_ddl_sql(w_node)
        self.col_refs = cols
        self.include_refs = inc_tuple
        self.unique = is_uq
        self.nulls = nulls
        self.using = using
        self.where_expr = w_node
        self.where_sql = w_sql
        self.storage_params = params_tuple
        self.name = name

    def _dedup_key(self) -> tuple[object, ...]:
        return (
            Index,
            tuple(_index_ref_dedup_key(r) for r in self.col_refs),
            tuple((c.owner, c.name) for c in self.include_refs),
            self.unique,
            self.nulls,
            self.using,
            self.where_sql,
            self.storage_params,
            self.name,
        )

    @staticmethod
    def col(target: ColBase | ExprBase, *, opclass: str | None = None) -> IndexCol:
        if not isinstance(target, (ColBase, ExprBase)):
            raise TypeError(
                f"pg.Index.col(...) expects a Col descriptor or Expr, got {type(target).__name__}"
            )
        oc = validate_opclass(opclass) if opclass is not None else None
        return IndexCol(target=target, order=IndexOrder.ASC, opclass=oc)

    @staticmethod
    def asc(
        target: ColBase | ExprBase,
        *,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> IndexCol:
        if not isinstance(target, (ColBase, ExprBase)):
            raise TypeError(
                f"pg.Index.asc(...) expects a Col descriptor or Expr, got {type(target).__name__}"
            )
        oc = validate_opclass(opclass) if opclass is not None else None
        order = _build_index_order(desc=False, nulls_first=nulls_first, nulls_last=nulls_last)
        return IndexCol(target=target, order=order, opclass=oc)

    @staticmethod
    def desc(
        target: ColBase | ExprBase,
        *,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> IndexCol:
        if not isinstance(target, (ColBase, ExprBase)):
            raise TypeError(
                f"pg.Index.desc(...) expects a Col descriptor or Expr, got {type(target).__name__}"
            )
        oc = validate_opclass(opclass) if opclass is not None else None
        order = _build_index_order(desc=True, nulls_first=nulls_first, nulls_last=nulls_last)
        return IndexCol(target=target, order=order, opclass=oc)


class Exclude(TableConstraint):
    """Typed PostgreSQL `EXCLUDE USING <method> (...) [WHERE (...)]` constraint."""

    __slots__ = ("elements", "name", "using", "where_expr", "where_sql")
    elements: tuple[tuple[ColBase, str | InfixOpBase], ...]
    using: IndexMethod | IndexAccessMethod
    where_expr: ExprNode | None
    where_sql: str | None
    name: str | None

    def __init__(
        self,
        *elements: tuple[ColBase, str | InfixOpBase],
        using: IndexMethod | IndexAccessMethod = IndexMethod.GIST,
        where: BoolPredicate | None = None,
        name: str | None = None,
    ) -> None:
        if not elements:
            raise SchemaLintError("pg.Exclude(...) requires at least one (col, op) pair.")
        validated: list[tuple[ColBase, str | InfixOpBase]] = []
        for elem in elements:
            if not isinstance(elem, tuple) or len(elem) != 2:
                raise TypeError(f"pg.Exclude(...) expects (Col, op) 2-tuples, got {elem!r}")
            c, op = elem
            if not isinstance(c, ColBase):
                raise TypeError(
                    f"pg.Exclude(...) element column must be Col, got {type(c).__name__}"
                )
            if isinstance(op, str):
                validate_pg_operator(op)
            elif not isinstance(op, InfixOp):
                raise TypeError(
                    f"pg.Exclude(...) operator must be str or pg.InfixOp, got {type(op).__name__}"
                )
            validated.append((c, op))
        if not isinstance(using, (IndexMethod, IndexAccessMethod)):
            raise TypeError(
                f"pg.Exclude(using=...) must be IndexMethod or IndexAccessMethod, "
                f"got {type(using).__name__}"
            )
        w_node: ExprNode | None = None
        w_sql: str | None = None
        if where is not None:
            w_node = coerce_bool_predicate(
                where, context="pg.Exclude(..., where=...)"
            )._as_expr_node()
            w_sql = to_ddl_sql(w_node)
        self.elements = tuple(validated)
        self.using = using
        self.where_expr = w_node
        self.where_sql = w_sql
        self.name = name

    def _dedup_key(self) -> tuple[object, ...]:
        return (
            Exclude,
            tuple(((c.owner, c.name), op) for c, op in self.elements),
            self.using,
            self.where_sql,
            self.name,
        )


class TemporalUnique(TableConstraint):
    """PostgreSQL 18 `UNIQUE (k1, ..., range_col WITHOUT OVERLAPS)` constraint."""

    __slots__ = ("col_refs", "name")
    col_refs: tuple[ColBase, ...]
    name: str | None

    def __init__(self, *cols: ColBase, name: str | None = None) -> None:
        if len(cols) < 2:
            raise SchemaLintError(
                "pg.TemporalUnique(...) requires at least two columns (key cols + trailing range)."
            )
        for c in cols:
            if not isinstance(c, ColBase):
                raise TypeError(
                    f"pg.TemporalUnique(...) expects Col descriptors, got {type(c).__name__}"
                )
        self.col_refs = cols
        self.name = name

    def _dedup_key(self) -> tuple[object, ...]:
        return (TemporalUnique, tuple((c.owner, c.name) for c in self.col_refs), self.name)


class ForeignKey(TableConstraint):
    """Composite or explicit table-level PostgreSQL `FOREIGN KEY` constraint."""

    __slots__ = (
        "auto_index",
        "defer",
        "enforced",
        "local_refs",
        "name",
        "on_delete",
        "period",
        "ref_cols",
    )
    local_refs: tuple[ColBase, ...]
    ref_cols: tuple[ColBase, ...]
    on_delete: OnDelete | SetNull
    defer: DeferMode
    auto_index: bool
    enforced: bool
    period: bool
    name: str | None

    def __init__(
        self,
        local_refs: Sequence[ColBase],
        ref_cols: Sequence[ColBase],
        *,
        on_delete: OnDelete | SetNull,
        defer: DeferMode = DeferMode.NOT_DEFERRABLE,
        auto_index: bool = True,
        enforced: bool = True,
        name: str | None = None,
    ) -> None:
        if not ref_cols:
            raise ValueError("pg.ForeignKey requires non-empty referenced columns (ref_cols).")
        if not local_refs or len(local_refs) != len(ref_cols):
            raise ValueError("pg.ForeignKey requires matching non-empty local_refs and ref_cols.")
        for c in local_refs:
            if not isinstance(c, ColBase):
                raise TypeError(
                    f"pg.ForeignKey local_refs expects Col descriptors, got {type(c).__name__}"
                )
        for c in ref_cols:
            if not isinstance(c, ColBase):
                raise TypeError(
                    f"pg.ForeignKey referenced columns must be Col descriptors, "
                    f"got {type(c).__name__}"
                )
        if not isinstance(on_delete, (OnDelete, SetNull)):
            raise TypeError(
                f"pg.ForeignKey on_delete must be OnDelete or SetNull, "
                f"got {type(on_delete).__name__}"
            )
        if not isinstance(defer, DeferMode):
            raise TypeError(f"pg.ForeignKey defer must be DeferMode, got {type(defer).__name__}")
        self.local_refs = tuple(local_refs)
        self.ref_cols = tuple(ref_cols)
        self.on_delete = on_delete
        self.defer = defer
        self.auto_index = bool(auto_index)
        self.enforced = bool(enforced)
        self.period = False
        self.name = name

    def _dedup_key(self) -> tuple[object, ...]:
        on_del = (
            ("set_null", tuple((c.owner, c.name) for c in self.on_delete.columns))
            if isinstance(self.on_delete, SetNull)
            else self.on_delete
        )
        return (
            type(self),
            tuple((c.owner, c.name) for c in self.local_refs),
            tuple((c.owner, c.name) for c in self.ref_cols),
            on_del,
            self.defer,
            self.auto_index,
            self.enforced,
            self.period,
            self.name,
        )


class TemporalForeignKey(ForeignKey):
    """PostgreSQL 18 `FOREIGN KEY (k..., PERIOD range) REFERENCES ... (k..., PERIOD range)`."""

    __slots__ = ()

    def __init__(
        self,
        local_refs: Sequence[ColBase],
        ref_cols: Sequence[ColBase],
        *,
        on_delete: OnDelete | SetNull,
        defer: DeferMode = DeferMode.NOT_DEFERRABLE,
        auto_index: bool = True,
        enforced: bool = True,
        name: str | None = None,
    ) -> None:
        if len(local_refs) < 2 or len(ref_cols) < 2:
            raise SchemaLintError(
                "pg.TemporalForeignKey requires at least two columns (key cols + trailing range)."
            )
        if on_delete is OnDelete.RESTRICT:
            raise SchemaLintError(
                "pg.TemporalForeignKey does not support OnDelete.RESTRICT in PostgreSQL 18; "
                "use OnDelete.NO_ACTION instead."
            )
        super().__init__(
            local_refs,
            ref_cols,
            on_delete=on_delete,
            defer=defer,
            auto_index=auto_index,
            enforced=enforced,
            name=name,
        )
        self.period = True
