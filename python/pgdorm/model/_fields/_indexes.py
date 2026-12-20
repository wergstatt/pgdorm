"""Index, external partition, and exclusion constraint declarations."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm._pgdorm import RustExpr
from pgdorm._pgdorm import validate_storage_param as _rust_validate_storage_param
from pgdorm.enums import (
    IndexMethod,
    IndexOrder,
    UniqueNulls,
    _require_enum,
)
from pgdorm.model._expr import (
    BoolPredicate,
    ExprBase,
    Extension,
    IndexAccessMethod,
    InfixOpBase,
    SchemaLintError,
    coerce_bool_predicate,
    normalize_unique_arg,
    validate_pg_operator,
    validate_qual_ident,
)
from pgdorm.model._fields._columns import ColBase

type ColRefArg = ColBase
type StorageParamValue = bool | int | float | str


def _format_storage_val(key: str, val: object) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(
                f"Index storage parameter {key!r} requires a finite float, got {val!r}"
            )
        return repr(val)
    if isinstance(val, str):
        return val
    raise TypeError(
        f"Index storage parameter {key!r} value must be bool | int | float | str, "
        f"got {type(val).__name__}"
    )


def _normalize_storage_params(
    with_: Mapping[str, StorageParamValue] | None,
) -> tuple[tuple[str, str], ...]:
    if with_ is None:
        return ()
    if not isinstance(with_, Mapping):
        raise TypeError(f"pg.Index(..., with_=...) expects a Mapping, got {type(with_).__name__}")
    out: list[tuple[str, str]] = []
    for key, val in with_.items():
        if not isinstance(key, str):
            raise TypeError(f"Index storage parameter key must be str, got {type(key).__name__}")
        raw_val = _format_storage_val(key, val)
        try:
            formatted = _rust_validate_storage_param(key, raw_val)
        except ValueError as exc:
            raise SchemaLintError(
                f"Invalid index storage parameter key/value ({key!r}={val!r}): {exc}"
            ) from exc
        out.append((key, formatted))
    return tuple(out)


def _validate_index_using(
    using: IndexMethod | IndexAccessMethod,
) -> IndexMethod | IndexAccessMethod:
    if isinstance(using, IndexAccessMethod):
        return using
    return _require_enum(using, IndexMethod, param="using")


def _set_attrs(obj: object, **attrs: object) -> None:
    for k, v in attrs.items():
        object.__setattr__(obj, k, v)


def _make_index_order(
    col: ColRefArg | ExprBase,
    *,
    desc: bool,
    nulls_first: bool,
    nulls_last: bool,
    opclass: str | None,
) -> _IndexOrder:
    if not isinstance(col, (ColBase, ExprBase)):
        raise TypeError(
            f"pg.Index column item expects a Col descriptor or Expr, got {type(col).__name__}"
        )
    if nulls_first and nulls_last:
        raise ValueError("Index column cannot specify both nulls_first=True and nulls_last=True.")
    return _IndexOrder(
        col_ref=col,
        desc=desc,
        nulls_first=nulls_first,
        nulls_last=nulls_last,
        opclass=validate_qual_ident("opclass", opclass) if opclass is not None else None,
    )


def _normalize_include_refs(include: Sequence[ColRefArg]) -> tuple[ColRefArg, ...]:
    if isinstance(include, (ColBase, str, bytes)) or not isinstance(include, Sequence):
        raise TypeError(
            "pg.Index(..., include=...) expects a sequence of Col descriptors, "
            f"got {type(include).__name__}"
        )
    out: list[ColRefArg] = []
    for item in include:
        if not isinstance(item, ColBase):
            raise TypeError(
                "pg.Index(..., include=...) entries must be Col descriptors (not expressions), "
                f"got {type(item).__name__}"
            )
        out.append(item)
    return tuple(out)


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexOrder:
    col_ref: ColRefArg | ExprBase
    desc: bool = False
    nulls_first: bool = False
    nulls_last: bool = False
    opclass: str | None = None


type IndexColArg = ColRefArg | _IndexOrder | ExprBase


def canonical_index_order(*, desc: bool, nulls_first: bool, nulls_last: bool) -> IndexOrder:
    if desc:
        return IndexOrder.DESC_NULLS_LAST if nulls_last else IndexOrder.DESC
    return IndexOrder.ASC_NULLS_FIRST if nulls_first else IndexOrder.ASC


@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    """Declarative table-level index (B-tree/GIN/GiST/BRIN/Hash/custom AM, `include`, `with_`)."""

    col_refs: tuple[IndexColArg, ...]
    unique: bool = False
    nulls: UniqueNulls | None = None
    where_sql: str | None = None
    where_cols: tuple[str, ...] = ()
    using: IndexMethod | IndexAccessMethod = IndexMethod.BTREE
    include_refs: tuple[ColRefArg, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()

    def __init__(
        self,
        first: IndexColArg,
        *rest: IndexColArg,
        unique: bool | UniqueNulls = False,
        where: BoolPredicate | None = None,
        using: IndexMethod | IndexAccessMethod = IndexMethod.BTREE,
        include: Sequence[ColRefArg] = (),
        with_: Mapping[str, StorageParamValue] | None = None,
    ) -> None:
        is_unique, nulls = normalize_unique_arg(unique, context="pg.Index(unique=...)")
        validated_using = _validate_index_using(using)
        include_refs = _normalize_include_refs(include)
        coerced_where = (
            coerce_bool_predicate(where, context="pg.Index(..., where=...)")
            if where is not None
            else None
        )
        _set_attrs(
            self,
            col_refs=(first, *rest),
            unique=is_unique,
            nulls=nulls,
            where_sql=coerced_where._rust.to_ddl_sql() if coerced_where is not None else None,
            where_cols=(
                tuple(coerced_where._rust.referenced_columns()) if coerced_where is not None else ()
            ),
            using=validated_using,
            include_refs=include_refs,
            storage_params=_normalize_storage_params(with_),
        )

    @staticmethod
    def col(
        col: ColRefArg | ExprBase,
        *,
        desc: bool = False,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> _IndexOrder:
        return _make_index_order(
            col, desc=desc, nulls_first=nulls_first, nulls_last=nulls_last, opclass=opclass
        )

    @staticmethod
    def asc(
        col: ColRefArg | ExprBase,
        *,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> _IndexOrder:
        return _make_index_order(
            col, desc=False, nulls_first=nulls_first, nulls_last=nulls_last, opclass=opclass
        )

    @staticmethod
    def desc(
        col: ColRefArg | ExprBase,
        *,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> _IndexOrder:
        return _make_index_order(
            col, desc=True, nulls_first=nulls_first, nulls_last=nulls_last, opclass=opclass
        )


def _normalize_exclude_element(
    item: tuple[ColRefArg, str | InfixOpBase],
) -> tuple[ColRefArg, str, Extension | None]:
    if not isinstance(item, tuple) or len(item) != 2:
        raise TypeError(
            f"pg.Exclude(...) elements must be (Col, operator) 2-tuples, got {type(item).__name__}"
        )
    col_ref, raw_op = item
    if isinstance(raw_op, InfixOpBase):
        return col_ref, raw_op.symbol, raw_op.extension
    if isinstance(raw_op, str):
        return col_ref, validate_pg_operator(raw_op), None
    raise TypeError(
        f"pg.Exclude(...) operator must be str or pg.InfixOp, got {type(raw_op).__name__}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class ExternalPartition:
    """Declarative extension-managed partitioning (e.g. TimescaleDB hypertables)."""

    extension: Extension
    columns: tuple[str, ...]

    def __init__(self, extension: Extension, *cols: str | ColBase) -> None:
        if not isinstance(extension, Extension):
            raise TypeError(
                f"pg.ExternalPartition(extension, ...) expects a pg.Extension, "
                f"got {type(extension).__name__}"
            )
        if not cols:
            raise SchemaLintError("pg.ExternalPartition(...) requires at least one column.")
        names: list[str] = []
        for item in cols:
            if isinstance(item, ColBase):
                names.append(item.name)
            elif isinstance(item, str) and item.strip():
                names.append(item)
            else:
                raise TypeError(
                    "pg.ExternalPartition(...) columns must be Col descriptors or non-empty str, "
                    f"got {type(item).__name__}"
                )
        object.__setattr__(self, "extension", extension)
        object.__setattr__(self, "columns", tuple(names))


@dataclass(frozen=True, kw_only=True, slots=True)
class Exclude:
    """Declarative PostgreSQL `EXCLUDE USING <method> (col WITH op, ...) [WHERE (...)]`."""

    elements: tuple[tuple[ColRefArg, str], ...]
    using: IndexMethod | IndexAccessMethod = IndexMethod.GIST
    where_sql: str | None = None
    where_cols: tuple[str, ...] = ()
    where_expr: RustExpr | None = None
    op_extensions: tuple[Extension, ...] = ()

    def __init__(
        self,
        *elements: tuple[ColRefArg, str | InfixOpBase],
        using: IndexMethod | IndexAccessMethod = IndexMethod.GIST,
        where: BoolPredicate | None = None,
    ) -> None:
        if not elements:
            raise SchemaLintError(
                "pg.Exclude(...) requires at least one (column, operator) element."
            )
        validated_using = _validate_index_using(using)
        parsed: list[tuple[ColRefArg, str]] = []
        op_exts: list[Extension] = []
        for elem in elements:
            col_ref, op_sym, ext = _normalize_exclude_element(elem)
            parsed.append((col_ref, op_sym))
            if ext is not None and ext not in op_exts:
                op_exts.append(ext)
        coerced_where = (
            coerce_bool_predicate(where, context="pg.Exclude(..., where=...)")
            if where is not None
            else None
        )
        _set_attrs(
            self,
            elements=tuple(parsed),
            using=validated_using,
            where_sql=coerced_where._rust.to_ddl_sql() if coerced_where is not None else None,
            where_cols=(
                tuple(coerced_where._rust.referenced_columns()) if coerced_where is not None else ()
            ),
            where_expr=coerced_where._rust if coerced_where is not None else None,
            op_extensions=tuple(op_exts),
        )
