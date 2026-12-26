"""Projection specs, PostgreSQL type families, and CTE join-key normalization."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustExpr
from pgdorm.enums import SearchOrder, _require_enum
from pgdorm.model import (
    Col,
    ColBase,
    ExprBase,
    NamedExpr,
    NamedExprBase,
    QueryBuildError,
)
from pgdorm.query._clauses._joins import (
    CteTarget,
    FromSource,
    FuncSource,
    TableSource,
    UnnestSource,
)

type CteJoinCol = ColBase | ExprBase | str
type CteJoinKey = CteJoinCol | Sequence[CteJoinCol]
type CteKeyArg = ColBase | NamedExprBase | str


def _extract_clause_key_names(
    raw: CteKeyArg | Sequence[CteKeyArg],
    *,
    clause: str,
) -> tuple[str, ...]:
    if isinstance(raw, (ColBase, NamedExpr, str)):
        items: tuple[object, ...] = (raw,)
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray, ExprBase)):
        items = tuple(raw)
    else:
        raise QueryBuildError(
            f"{clause} expects Col, aliased Expr, column name, or a non-empty sequence of them, "
            f"got {raw!r}"
        )
    if not items:
        raise QueryBuildError(f"{clause} requires at least one column")
    names: list[str] = []
    for key in items:
        if isinstance(key, (ColBase, NamedExpr)):
            names.append(key.name)
        elif isinstance(key, str) and key.strip():
            names.append(key)
        else:
            raise QueryBuildError(
                f"{clause} expects Col, aliased Expr, or non-empty column name, got {key!r}"
            )
    return tuple(names)


@dataclass(frozen=True, kw_only=True, slots=True)
class SearchClause:
    """Typed `SEARCH DEPTH|BREADTH FIRST BY <by> SET <set_col>` clause for `recursive_cte`."""

    order: SearchOrder
    by: CteKeyArg | Sequence[CteKeyArg]
    set_col: str

    def __post_init__(self) -> None:
        _require_enum(self.order, SearchOrder, param="order")
        _extract_clause_key_names(self.by, clause="SearchClause(by=...)")
        if not isinstance(self.set_col, str) or not self.set_col.strip():
            raise QueryBuildError("SearchClause(set_col=...) requires a non-empty output column")

    def _key_names(self) -> tuple[str, ...]:
        return _extract_clause_key_names(self.by, clause="SearchClause(by=...)")


@dataclass(frozen=True, kw_only=True, slots=True)
class CycleClause:
    """Typed `CYCLE <columns> SET <set_col> USING <using_col>` clause for `recursive_cte`."""

    columns: CteKeyArg | Sequence[CteKeyArg]
    set_col: str = "is_cycle"
    using_col: str = "path"

    def __post_init__(self) -> None:
        _extract_clause_key_names(self.columns, clause="CycleClause(columns=...)")
        if not isinstance(self.set_col, str) or not self.set_col.strip():
            raise QueryBuildError("CycleClause(set_col=...) requires a non-empty output column")
        if not isinstance(self.using_col, str) or not self.using_col.strip():
            raise QueryBuildError("CycleClause(using_col=...) requires a non-empty output column")
        if self.set_col == self.using_col:
            raise QueryBuildError(
                f"CycleClause set_col and using_col must differ (both are {self.set_col!r})"
            )

    def _key_names(self) -> tuple[str, ...]:
        return _extract_clause_key_names(self.columns, clause="CycleClause(columns=...)")


@dataclass(frozen=True, kw_only=True, slots=True)
class AllTableCols:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectedCols:
    cols: tuple[tuple[str | None, str], ...]
    pg_types: tuple[str | None, ...] = ()
    col_descs: tuple[ColBase | None, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectedExprs:
    exprs: tuple[tuple[RustExpr, str | None], ...]
    meta: tuple[tuple[str | None, str | None], ...] = ()
    subqueries: tuple[object, ...] = ()
    raw_items: tuple[ColBase | ExprBase, ...] = ()
    col_descs: tuple[ColBase | None, ...] = ()
    col_refs: tuple[tuple[str | None, str] | None, ...] = ()


type Projection = AllTableCols | SelectedCols | SelectedExprs


_PG_TYPE_FAMILY: frozendict[str, str] = frozendict(
    {
        alias: fam
        for fam, names in (
            ("string", "text|varchar|character varying|char|character|bpchar|citext"),
            ("int", "int2|smallint|int4|int|integer|int8|bigint"),
            ("number", "float4|real|float8|double precision|numeric|decimal"),
            (
                "timestamp",
                "timestamp|timestamptz|timestamp without time zone|timestamp with time zone",
            ),
            ("bool", "bool|boolean"),
        )
        for alias in names.split("|")
    }
)


def pg_type_family(pg_type: str) -> str:
    norm = pg_type.strip().lower()
    if norm.startswith("custom:"):
        return norm
    if norm.endswith("[]"):
        return f"{pg_type_family(norm[:-2])}[]"
    base = norm.split("(", 1)[0].strip()
    return _PG_TYPE_FAMILY.get(base, base)


def extract_select_projected_cols(
    source: FromSource, projection: object
) -> list[tuple[str | None, str | None]]:
    if isinstance(projection, AllTableCols):
        if isinstance(source, TableSource):
            tbl = source.table
            cols: list[tuple[str | None, str | None]] = [
                (name, tbl.__pg_columns__[name].pg_type) for name in tbl.__pg_column_order__
            ]
            if tbl.__pg_optimistic_lock__:
                cols.append(("xmin", "xid"))
            return cols
        if isinstance(source, UnnestSource):
            return [
                (name, ty.canonical)
                for name, ty in zip(source.columns, source.column_types, strict=True)
            ]
        if isinstance(source, FuncSource):
            return [(source.alias, source.func_expr._pg_type)]
        return []
    if isinstance(projection, SelectedCols):
        return [
            (name, ty) for (_, name), ty in zip(projection.cols, projection.pg_types, strict=True)
        ]
    assert isinstance(projection, SelectedExprs)
    return list(projection.meta)


def build_projected_cols_map(
    owner_desc: str,
    raw_cols: Sequence[tuple[str | None, str | None]],
    *,
    explicit_columns: Sequence[str] = (),
) -> frozendict[str, str | None]:
    if explicit_columns:
        if raw_cols and len(explicit_columns) != len(raw_cols):
            raise QueryBuildError(
                f"{owner_desc} declares {len(explicit_columns)} explicit column(s) "
                f"but query projects {len(raw_cols)}"
            )
        entries: Sequence[tuple[str | None, str | None]] = [
            (col_name, raw_cols[idx][1] if idx < len(raw_cols) else None)
            for idx, col_name in enumerate(explicit_columns)
        ]
    else:
        entries = raw_cols
    out: dict[str, str | None] = {}
    for col_name, pg_ty in entries:
        if col_name is None:
            continue
        if not col_name.strip():
            raise QueryBuildError(f"{owner_desc} contains an empty/whitespace column name")
        if col_name in out:
            raise QueryBuildError(
                f"{owner_desc} projects duplicate column name {col_name!r}; "
                "add .alias(...) to disambiguate"
            )
        out[col_name] = pg_ty
    return frozendict(out)


def resolve_projected_col_ref[T](
    owner_desc: str,
    qualifier: str,
    projected: frozendict[str, str | None],
    key: Col[T] | NamedExpr[T],
) -> NamedExpr[T]:
    if not isinstance(key, (ColBase, NamedExpr)):
        raise QueryBuildError(
            f"{owner_desc}[...] expects a Col or aliased Expr (.alias(...)), "
            f"got {type(key).__name__}"
        )
    col_name = key.name
    if col_name not in projected:
        raise QueryBuildError(
            f"Column {col_name!r} is not projected by {owner_desc} (available: {sorted(projected)})"
        )
    proj_ty = projected[col_name]
    key_ty = key.pg_type if isinstance(key, ColBase) else key._pg_type
    if (
        proj_ty is not None
        and key_ty is not None
        and pg_type_family(proj_ty) != pg_type_family(key_ty)
    ):
        raise QueryBuildError(
            f"Column {col_name!r} on {owner_desc} has PostgreSQL type {proj_ty!r}, "
            f"which is incompatible with key type {key_ty!r}"
        )
    return NamedExpr(
        RustExpr.column(col_name, qualifier),
        pg_type=proj_ty or key_ty,
        col_ref=(qualifier, col_name),
    )


def _extract_cte_join_col(
    item: CteJoinCol, *, side: str, default_qual: str = ""
) -> tuple[str, str]:
    raw: object = item  # typing-boundary: runtime guard for untyped callers
    match raw:
        case ColBase():
            return raw.qualifier, raw.name
        case ExprBase(_col_ref=(q, name)):
            return q or default_qual, name
        case str() if raw:
            return default_qual, raw
        case _:
            raise TypeError(f"Unsupported {side} join column: {item!r}")


def _to_col_seq(val: CteJoinKey) -> tuple[CteJoinCol, ...]:
    return (val,) if isinstance(val, (ColBase, ExprBase, str)) else tuple(val)


def normalize_cte_join_pairs(
    target: CteTarget,
    left: CteJoinKey | None,
    right: CteJoinKey | None,
    on: Sequence[tuple[CteJoinCol, CteJoinCol]] | None,
) -> tuple[tuple[str, str, str, str], ...]:
    if on is not None:
        if left is not None or right is not None:
            raise QueryBuildError("Select.join_cte(...) accepts (left, right) or on=..., not both")
        if not on:
            raise QueryBuildError("Select.join_cte(..., on=...) requires at least one column pair")
        raw_pairs = tuple(on)
    else:
        if left is None or right is None:
            raise QueryBuildError("Select.join_cte(...) requires (left, right) or on=[...]")
        lseq, rseq = _to_col_seq(left), _to_col_seq(right)
        if not lseq or len(lseq) != len(rseq):
            raise QueryBuildError(
                f"Select.join_cte(...) left/right key lengths must be non-empty and equal "
                f"(got {len(lseq)} and {len(rseq)})"
            )
        raw_pairs = tuple(zip(lseq, rseq, strict=True))
    return tuple(
        (
            *_extract_cte_join_col(l_col, side="left"),
            *_extract_cte_join_col(r_col, side="right", default_qual=target.name),
        )
        for l_col, r_col in raw_pairs
    )
