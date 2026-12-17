"""Attach `.matches(target)` onto `_pgdorm` integrity violation exceptions."""

from pgdorm._pgdorm import (
    CheckViolationError,
    ForeignKeyViolationError,
    UniqueViolationError,
)
from pgdorm.model._auto_ident import auto_ck_ident, auto_fk_ident, auto_pk_ident, auto_uq_ident
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import Check, ForeignKey, TemporalForeignKey, Unique


def _col_table(col: object, fallback: str | None) -> str | None:
    if isinstance(col, ColBase) and col.owner is not None:
        return col.owner.__pg_table__
    return fallback  # pragma: no cover - ColBase on Table always has owner


def _col_names(cols: tuple[object, ...]) -> list[str]:
    return [c.name for c in cols if isinstance(c, ColBase)]


def _match_unique(exc: UniqueViolationError, target: object) -> bool:
    if not isinstance(cname := getattr(exc, "constraint_name", None), str):
        return False
    tname: str | None = getattr(exc, "table_name", None)
    match target:
        case str():
            return cname == target
        case Unique(col_refs=refs):
            tbl = _col_table(refs[0], tname)
            return tbl is not None and cname == auto_uq_ident(tbl, _col_names(refs))
        case ColBase():
            tbl = _col_table(target, tname)
            return tbl is not None and (
                (target.primary_key and cname == auto_pk_ident(tbl, (target.name,)))
                or cname == auto_uq_ident(tbl, (target.name,))
            )
        case _:
            return False


def _match_check(exc: CheckViolationError, target: object) -> bool:
    if not isinstance(cname := getattr(exc, "constraint_name", None), str):
        return False
    match target:
        case str():
            return cname == target
        case Check(expr_sql=sql):
            tname: str | None = getattr(exc, "table_name", None)
            return tname is not None and cname == auto_ck_ident(tname, sql)
        case _:
            return False


def _match_fk(exc: ForeignKeyViolationError, target: object) -> bool:
    if not isinstance(cname := getattr(exc, "constraint_name", None), str):
        return False
    match target:
        case str():
            return cname == target
        case (
            ForeignKey(local_refs=lrefs, ref_cols=rcols)
            | TemporalForeignKey(local_refs=lrefs, ref_cols=rcols)
        ):
            tbl = _col_table(lrefs[0], getattr(exc, "table_name", None))
            ref_tbl = _col_table(rcols[0], None)
            return (
                tbl is not None
                and ref_tbl is not None
                and cname == auto_fk_ident(tbl, _col_names(lrefs), ref_tbl, _col_names(rcols))
            )
        case ColBase() if target.owner is not None:
            return any(
                fk.columns == (target.name,) and fk.name == cname
                for fk in getattr(target.owner, "__pg_resolved_fks__", ())
            )
        case _:
            return False


def install_violation_matchers() -> None:
    """Install `.matches(target)` on `_pgdorm` violation exception classes."""
    UniqueViolationError.matches = _match_unique  # ty: ignore[invalid-assignment]
    CheckViolationError.matches = _match_check  # ty: ignore[invalid-assignment]
    ForeignKeyViolationError.matches = _match_fk  # ty: ignore[invalid-assignment]
