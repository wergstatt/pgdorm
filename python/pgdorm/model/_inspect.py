"""Public typed constraint and index name lookup helpers (avoids `.__pg_*__` dunders)."""

from collections.abc import Sequence

from pgdorm.enums import ConstraintKind, IndexMethod, _require_opt_enum
from pgdorm.model._auto_ident import auto_pk_ident, auto_uq_ident, expr_slug
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    Check,
    IndexAccessMethod,
    IndexColArg,
    _IndexOrder,
)
from pgdorm.model._expr import BoolPredicate, ExprBase, coerce_bool_predicate
from pgdorm.model._rules_constraints import all_table_indexes
from pgdorm.model._table import AnyTable

type ConstraintKindArg = ConstraintKind


def _resolve_table_cols(table: AnyTable, cols: Sequence[ColBase]) -> tuple[str, ...]:
    names: list[str] = []
    for col in cols:
        if not isinstance(col, ColBase):
            raise TypeError(
                f"Expected Col descriptors on {table.__name__}, got {type(col).__name__}"
            )
        if (
            col.name not in table.__pg_columns__
            or col.owner.__pg_table__ != table.__pg_table__
            or col.owner.__pg_schema__ != table.__pg_schema__
        ):
            raise ValueError(
                f"Column {col.owner.__name__}.{col.name} does not belong to {table.__name__}"
            )
        names.append(col.name)
    return tuple(names)


def _match_check_constraint(table: AnyTable, check: Check | BoolPredicate) -> str:
    expr_sql = (
        check.expr_sql
        if isinstance(check, Check)
        else coerce_bool_predicate(
            check, context="pg.constraint_name(..., check=...)"
        )._rust.to_ddl_sql()
    )
    for chk in table.__pg_resolved_checks__:
        if chk.expr_sql == expr_sql and chk.name is not None:
            return chk.name
    raise LookupError(f"No CHECK constraint matching {expr_sql!r} on {table.__name__}")


def _collect_constraint_matches(
    table: AnyTable, col_names: tuple[str, ...], kind: ConstraintKindArg | None
) -> list[tuple[str, str]]:
    matches: list[tuple[str, str]] = []
    if kind in (None, ConstraintKind.FK):
        matches.extend(
            ("fk", fk.name)
            for fk in table.__pg_resolved_fks__
            if fk.columns == col_names and fk.name is not None
        )
    if kind in (None, ConstraintKind.UNIQUE):
        matches.extend(
            ("unique", uq.name)
            for uq in table.__pg_resolved_uniques__
            if uq.columns == col_names and uq.name is not None
        )
        if len(col_names) == 1 and table.__pg_columns__[col_names[0]].unique:
            matches.append(("unique", auto_uq_ident(table.__pg_table__, col_names)))
    if kind in (None, ConstraintKind.TEMPORAL):
        matches.extend(
            ("temporal", tc.name)
            for tc in table.__pg_resolved_temporal__
            if (*tc.columns, tc.range_column) == col_names and tc.name is not None
        )
    if kind in (None, ConstraintKind.EXCLUDE):
        matches.extend(
            ("exclude", ex.name)
            for ex in table.__pg_resolved_excludes__
            if tuple(c for c, _ in ex.elements) == col_names
        )
    if kind in (None, ConstraintKind.PK) and table.__pg_pk_order__ == col_names and col_names:
        matches.append(("pk", auto_pk_ident(table.__pg_table__, col_names)))
    return matches


def constraint_name(
    table: AnyTable,
    *cols: ColBase,
    kind: ConstraintKindArg | None = None,
    check: Check | BoolPredicate | None = None,
) -> str:
    """Return the resolved PostgreSQL constraint name on `table`."""
    _require_opt_enum(kind, ConstraintKind, param="kind")
    if check is not None:
        if cols or kind not in (None, ConstraintKind.CHECK):
            raise ValueError(
                "pg.constraint_name(..., check=...) cannot combine columns or non-check kind."
            )
        return _match_check_constraint(table, check)
    if kind == ConstraintKind.PK and not cols:
        if not table.__pg_pk_order__:
            raise LookupError(f"Table {table.__name__} has no primary key")
        return auto_pk_ident(table.__pg_table__, table.__pg_pk_order__)
    if not cols:
        raise ValueError(
            "pg.constraint_name() requires column(s), check=..., or kind=ConstraintKind.PK."
        )
    col_names = _resolve_table_cols(table, cols)
    matches = _collect_constraint_matches(table, col_names, kind)
    if not matches:
        raise LookupError(f"No matching constraint on {table.__name__} for columns {col_names!r}")
    if len(matches) > 1:
        kinds = ", ".join(sorted({k for k, _ in matches}))
        raise ValueError(
            f"Multiple constraints match {table.__name__}{col_names!r} ({kinds}); pass kind=..."
        )
    return matches[0][1]


def _index_arg_name(table: AnyTable, item: IndexColArg) -> str:
    match item:
        case _IndexOrder(col_ref=ref):
            if isinstance(ref, ExprBase):
                return expr_slug(ref._rust.to_ddl_sql())
            return _resolve_table_cols(table, (ref,))[0]
        case ExprBase():
            return expr_slug(item._rust.to_ddl_sql())
        case _:
            return _resolve_table_cols(table, (item,))[0]


def index_name(
    table: AnyTable,
    *cols: IndexColArg,
    unique: bool | None = None,
    partial: bool | None = None,
    where: BoolPredicate | None = None,
    using: IndexMethod | IndexAccessMethod | None = None,
) -> str:
    """Return the resolved PostgreSQL index name on `table` (explicit or auto-FK)."""
    using_cmp: IndexMethod | str | None
    if isinstance(using, IndexAccessMethod):
        using_cmp = using.name
    else:
        using_cmp = _require_opt_enum(using, IndexMethod, param="using")
    col_names = tuple(_index_arg_name(table, c) for c in cols)
    where_sql = (
        coerce_bool_predicate(where, context="pg.index_name(..., where=...)")._rust.to_ddl_sql()
        if where is not None
        else None
    )
    matches = [
        idx
        for idx in all_table_indexes(table)
        if (not col_names or idx.columns == col_names)
        and (unique is None or idx.unique is unique)
        and (partial is None or (idx.where_sql is not None) is partial)
        and (where_sql is None or idx.where_sql == where_sql)
        and (using_cmp is None or idx.using == using_cmp)
    ]
    if not matches:
        raise LookupError(f"No matching index on {table.__name__} for columns {col_names!r}")
    if len(matches) > 1:
        names = ", ".join(m.name for m in matches)
        raise ValueError(
            f"Multiple indexes match on {table.__name__} ({names}); narrow with unique=, partial=, "
            "where=, or using=."
        )
    return matches[0].name
