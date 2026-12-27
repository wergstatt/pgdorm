"""Deterministic PostgreSQL constraint and index name lookup helpers."""

from pgdorm.enums import ConstraintKind, IndexMethod
from pgdorm.model._expr import (
    BoolPredicate,
    ExprBase,
    IndexAccessMethod,
    auto_pk_ident,
    auto_uq_ident,
    coerce_bool_predicate,
    to_ddl_sql,
)
from pgdorm.model._fields import ColBase
from pgdorm.model._rules._constraints import Check, IndexCol
from pgdorm.model._rules._ir import ResolvedIndex


def _lookup_pk_name(table: type[object]) -> str:
    pk_order: tuple[str, ...] = getattr(table, "__pg_pk_order__", ())
    if not pk_order:
        raise LookupError(f"Table {table.__name__} has no primary key.")
    return auto_pk_ident(str(getattr(table, "__pg_table__", "")), pk_order)


def _lookup_check_name(table: type[object], check: Check | BoolPredicate) -> str:
    target_sql = (
        check.expr_sql
        if isinstance(check, Check)
        else to_ddl_sql(
            coerce_bool_predicate(check, context="constraint_name(check=...)")._as_expr_node()
        )
    )
    for ck in getattr(table, "__pg_resolved_checks__", ()):
        if ck.expr_sql == target_sql:
            return ck.name
    raise LookupError(f"No CHECK constraint matching {target_sql!r} on {table.__name__}.")


def _matching_unique_names(table: type[object], cnames: tuple[str, ...]) -> list[str]:
    tbl_name = str(getattr(table, "__pg_table__", ""))
    out = [uq.name for uq in getattr(table, "__pg_resolved_uniques__", ()) if uq.columns == cnames]
    if len(cnames) == 1:
        col = getattr(table, "__pg_columns__", {}).get(cnames[0])
        if col is not None and col.unique:
            nnd = col.nulls is not None and col.nulls.value == "not_distinct"
            out.append(auto_uq_ident(tbl_name, cnames, nulls_not_distinct=nnd))
    return out


def _matching_constraints(
    table: type[object], cnames: tuple[str, ...], kind: ConstraintKind | None
) -> list[str]:
    tbl_name = str(getattr(table, "__pg_table__", ""))
    out: list[str] = []
    if kind in (None, ConstraintKind.PK) and getattr(table, "__pg_pk_order__", ()) == cnames:
        out.append(auto_pk_ident(tbl_name, cnames))
    if kind in (None, ConstraintKind.FK):
        out.extend(
            fk.name
            for fk in getattr(table, "__pg_resolved_fks__", ())
            if fk.columns == cnames and fk.name
        )
    if kind in (None, ConstraintKind.UNIQUE):
        out.extend(_matching_unique_names(table, cnames))
    if kind in (None, ConstraintKind.TEMPORAL):
        out.extend(
            tc.name
            for tc in getattr(table, "__pg_resolved_temporal__", ())
            if (*tc.columns, tc.range_column) == cnames
        )
    if kind in (None, ConstraintKind.EXCLUDE):
        out.extend(
            ex.name
            for ex in getattr(table, "__pg_resolved_excludes__", ())
            if tuple(c for c, _ in ex.elements) == cnames
        )
    return out


def constraint_name(
    table: type[object],
    *cols: ColBase,
    kind: ConstraintKind | None = None,
    check: Check | BoolPredicate | None = None,
) -> str:
    """Look up the deterministic PostgreSQL constraint name for a table."""
    if kind is not None and not isinstance(kind, ConstraintKind):
        raise TypeError(f"kind must be a ConstraintKind enum member, got {kind!r}")
    for c in cols:
        if not isinstance(c, ColBase):
            raise TypeError(f"Expected Col descriptors, got {type(c).__name__}")
        if c.owner is not table and not issubclass(table, c.owner):
            raise ValueError(f"Column '{c.name}' does not belong to {table.__name__}.")
    if check is not None:
        if cols:
            raise ValueError("constraint_name() cannot combine column args with check=.")
        return _lookup_check_name(table, check)
    if kind is ConstraintKind.PK:
        return _lookup_pk_name(table)
    if not cols:
        raise ValueError("constraint_name() requires column arguments (or kind=PK / check=).")
    cnames = tuple(c.name for c in cols)
    matches = _matching_constraints(table, cnames, kind)
    if not matches:
        raise LookupError(f"No matching constraint on {table.__name__} for columns {cnames}.")
    if len(matches) > 1:
        raise ValueError(
            f"Multiple constraints match {table.__name__}{cnames}: {matches}; pass `kind=`."
        )
    return matches[0]


def _extract_index_lookup_keys(
    cols: tuple[ColBase | ExprBase | IndexCol, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    names: list[str] = []
    orders: list[str] = []
    has_order = False
    for c in cols:
        target = c.target if isinstance(c, IndexCol) else c
        if isinstance(c, IndexCol) and c.order.value:
            has_order = True
        orders.append(c.order.value if isinstance(c, IndexCol) else "")
        names.append(
            target.name if isinstance(target, ColBase) else to_ddl_sql(target._as_expr_node())
        )
    return tuple(names), (tuple(orders) if has_order else ())


def index_name(
    table: type[object],
    *cols: ColBase | ExprBase | IndexCol,
    using: IndexMethod | IndexAccessMethod | None = None,
    where: BoolPredicate | None = None,
    partial: bool = False,
) -> str:
    """Look up the deterministic PostgreSQL index name on `table`."""
    candidates: list[ResolvedIndex] = list(getattr(table, "__pg_resolved_indexes__", ()))
    if cols:
        wanted_cols, wanted_orders = _extract_index_lookup_keys(cols)
        candidates = [
            ix
            for ix in candidates
            if ix.columns == wanted_cols
            and (not wanted_orders or tuple(str(o) for o in ix.column_orders) == wanted_orders)
        ]
    if using is not None:
        want_u = str(using).lower()
        candidates = [ix for ix in candidates if str(ix.using).lower() == want_u]
    if where is not None:
        want_w = to_ddl_sql(
            coerce_bool_predicate(where, context="index_name(where=...)")._as_expr_node()
        )
        candidates = [ix for ix in candidates if ix.where_sql == want_w]
    elif partial:
        candidates = [ix for ix in candidates if ix.where_sql is not None]
    if not candidates:
        raise LookupError(f"No matching index on {table.__name__}.")
    if len(candidates) > 1:
        raise ValueError(
            f"Multiple indexes match on {table.__name__}: {[c.name for c in candidates]}"
        )
    return candidates[0].name


__all__ = ["constraint_name", "index_name"]
