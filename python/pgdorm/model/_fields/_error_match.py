"""Attach `.matches(target)` onto `_pgdorm` integrity violation exceptions."""

from pgdorm._pgdorm import (
    CheckViolationError,
    ExclusionViolationError,
    ForeignKeyViolationError,
    NotNullViolationError,
    RestrictViolationError,
    UniqueViolationError,
)
from pgdorm.model._expr import (
    auto_ck_ident,
    auto_ex_ident,
    auto_fk_ident,
    auto_pk_ident,
    auto_temporal_ident,
    auto_uq_ident,
)
from pgdorm.model._fields._columns import ColBase
from pgdorm.model._fields._constraints import (
    Check,
    Exclude,
    ForeignKey,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
)


def _col_table(col: object, fallback: str | None) -> str | None:
    if isinstance(col, ColBase) and col.owner is not None:
        return col.owner.__pg_table__
    return fallback  # pragma: no cover - ColBase on Table always has owner


def _schema_matches(exc: object, col: object) -> bool:
    exc_schema: str | None = getattr(exc, "schema_name", None)
    if exc_schema is None or not isinstance(col, ColBase) or col.owner is None:
        return True
    owner_schema: str | None = col.owner.__pg_schema__
    return owner_schema is None or exc_schema == owner_schema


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
            return (
                tbl is not None
                and _schema_matches(exc, refs[0])
                and cname == auto_uq_ident(tbl, _col_names(refs))
            )
        case ColBase():
            tbl = _col_table(target, tname)
            return (
                tbl is not None
                and _schema_matches(exc, target)
                and (
                    (target.primary_key and cname == auto_pk_ident(tbl, (target.name,)))
                    or cname == auto_uq_ident(tbl, (target.name,))
                )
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


def _match_fk(exc: ForeignKeyViolationError | RestrictViolationError, target: object) -> bool:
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
                and _schema_matches(exc, lrefs[0])
                and cname == auto_fk_ident(tbl, _col_names(lrefs), ref_tbl, _col_names(rcols))
            )
        case ColBase() if target.owner is not None:
            return _schema_matches(exc, target) and any(
                fk.columns == (target.name,) and fk.name == cname
                for fk in getattr(target.owner, "__pg_resolved_fks__", ())
            )
        case _:
            return False


def _match_exclusion(exc: ExclusionViolationError, target: object) -> bool:
    if not isinstance(cname := getattr(exc, "constraint_name", None), str):
        return False
    tname: str | None = getattr(exc, "table_name", None)
    match target:
        case str():
            return cname == target
        case TemporalUnique(col_refs=refs):
            tbl = _col_table(refs[0], tname)
            names = _col_names(refs)
            return (
                tbl is not None
                and _schema_matches(exc, refs[0])
                and cname == auto_temporal_ident(tbl, names[:-1], names[-1], is_pk=False)
            )
        case Exclude(elements=els, using=using, where_sql=where_sql):
            tbl = _col_table(els[0][0], tname)
            resolved_els = [(c.name, op) for c, op in els]
            return (
                tbl is not None
                and _schema_matches(exc, els[0][0])
                and cname == auto_ex_ident(tbl, str(using), resolved_els, where_sql)
            )
        case _:
            return False


def _match_not_null(exc: NotNullViolationError, target: object) -> bool:
    col_name: str | None = getattr(exc, "column_name", None)
    cname: str | None = getattr(exc, "constraint_name", None)
    match target:
        case str():
            return (col_name is not None and col_name == target) or (
                cname is not None and cname == target
            )
        case ColBase():
            tname: str | None = getattr(exc, "table_name", None)
            tbl = _col_table(target, tname)
            return (
                col_name == target.name
                and tbl is not None
                and (tname is None or tname == tbl)
                and _schema_matches(exc, target)
            )
        case _:
            return False


def install_violation_matchers() -> None:
    """Install `.matches(target)` on `_pgdorm` violation exception classes."""
    UniqueViolationError.matches = _match_unique  # ty: ignore[invalid-assignment]
    CheckViolationError.matches = _match_check  # ty: ignore[invalid-assignment]
    ForeignKeyViolationError.matches = _match_fk  # ty: ignore[invalid-assignment]
    RestrictViolationError.matches = _match_fk  # ty: ignore[invalid-assignment]
    ExclusionViolationError.matches = _match_exclusion  # ty: ignore[invalid-assignment]
    NotNullViolationError.matches = _match_not_null  # ty: ignore[invalid-assignment]
