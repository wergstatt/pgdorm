"""Attach `.matches(target)` onto `_pgdorm` integrity violation exceptions."""

from pgdorm._pgdorm import (
    CheckViolationError,
    ForeignKeyViolationError,
    UniqueViolationError,
)
from pgdorm.model._auto_ident import auto_ck_ident, auto_fk_ident, auto_pk_ident, auto_uq_ident
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import Check, ForeignKey, Unique


def _col_table(col: object, fallback: str | None) -> str | None:
    if isinstance(col, ColBase) and col.owner is not None:
        return col.owner.__pg_table__
    return fallback  # pragma: no cover - ColBase on Table always has owner


def _col_names(cols: tuple[object, ...]) -> list[str]:
    return [c.name for c in cols if isinstance(c, ColBase)]


def _match_unique(exc: UniqueViolationError, target: object) -> bool:
    cname = getattr(exc, "constraint_name", None)
    if not isinstance(cname, str):
        return False
    if isinstance(target, str):
        return cname == target
    tname: str | None = getattr(exc, "table_name", None)
    if isinstance(target, Unique):
        tbl = _col_table(target.col_refs[0], tname)
        return tbl is not None and cname == auto_uq_ident(tbl, _col_names(target.col_refs))
    if isinstance(target, ColBase):
        tbl = _col_table(target, tname)
        if tbl is None:  # pragma: no cover - ColBase on Table always has owner
            return False
        if target.primary_key and cname == auto_pk_ident(tbl, (target.name,)):
            return True
        return cname == auto_uq_ident(tbl, (target.name,))
    return False


def _match_check(exc: CheckViolationError, target: object) -> bool:
    cname = getattr(exc, "constraint_name", None)
    if not isinstance(cname, str):
        return False
    if isinstance(target, str):
        return cname == target
    if isinstance(target, Check):
        tname: str | None = getattr(exc, "table_name", None)
        return tname is not None and cname == auto_ck_ident(tname, target.expr_sql)
    return False


def _match_fk(exc: ForeignKeyViolationError, target: object) -> bool:
    cname = getattr(exc, "constraint_name", None)
    if not isinstance(cname, str):
        return False
    if isinstance(target, str):
        return cname == target
    tname: str | None = getattr(exc, "table_name", None)
    if isinstance(target, ForeignKey):
        tbl = _col_table(target.local_refs[0], tname)
        ref_tbl = _col_table(target.ref_cols[0], None)
        return (
            tbl is not None
            and ref_tbl is not None
            and cname
            == auto_fk_ident(
                tbl, _col_names(target.local_refs), ref_tbl, _col_names(target.ref_cols)
            )
        )
    if isinstance(target, ColBase) and target.owner is not None:
        return any(
            fk.columns == (target.name,) and fk.name == cname
            for fk in getattr(target.owner, "__pg_resolved_fks__", ())
        )
    return False


def install_violation_matchers() -> None:
    """Install `.matches(target)` on `_pgdorm` violation exception classes."""
    UniqueViolationError.matches = _match_unique  # ty: ignore[invalid-assignment]
    CheckViolationError.matches = _match_check  # ty: ignore[invalid-assignment]
    ForeignKeyViolationError.matches = _match_fk  # ty: ignore[invalid-assignment]
