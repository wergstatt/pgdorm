"""Typed constraint/column matcher for `PostgresError.matches(...)`."""

from collections.abc import Callable, Sequence

from pgdorm.model import (
    Check,
    ColBase,
    Exclude,
    ForeignKey,
    Table,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
    auto_ck_ident,
    auto_ex_ident,
    auto_fk_ident,
    auto_pk_ident,
    auto_temporal_ident,
    auto_uq_ident,
)


def _owner_matches(err: object, owner: type[Table] | None) -> bool:
    if owner is None:
        return True
    err_schema: str | None = getattr(err, "schema_name", None)
    err_table: str | None = getattr(err, "table_name", None)
    if err_schema is not None and err_schema != owner.__pg_schema__:
        return False
    return not (err_table is not None and err_table != owner.__pg_table__)


def _col_owner(col: object) -> type[Table] | None:
    owner = getattr(col, "owner", None)
    return owner if isinstance(owner, type) and issubclass(owner, Table) else None


def _resolve_col_names(cols: Sequence[object]) -> tuple[type[Table] | None, tuple[str, ...]]:
    owner: type[Table] | None = None
    names: list[str] = []
    for c in cols:
        if isinstance(c, ColBase):
            if owner is None:
                owner = _col_owner(c)
            names.append(c.name)
        elif isinstance(c, str):
            names.append(c)
    return owner, tuple(names)


def _match_column_error(err: object, col: ColBase, kind: str) -> bool:
    owner = _col_owner(col)
    if not _owner_matches(err, owner):
        return False
    if kind == "not_null":
        return getattr(err, "column_name", None) == col.name
    cname: str | None = getattr(err, "constraint_name", None)
    if not cname or owner is None:
        return False
    tname = owner.__pg_table__
    if kind == "unique":
        candidates = {
            auto_uq_ident(tname, (col.name,)),
            auto_pk_ident(tname, (col.name,)),
            f"uq__{tname}__{col.name}",
            f"{tname}_{col.name}_key",
        }
        for uq in getattr(owner, "__pg_resolved_uniques__", ()):
            if getattr(uq, "columns", ()) == (col.name,) and getattr(uq, "name", None):
                candidates.add(uq.name)
        return cname in candidates
    if kind == "fk":
        return any(
            getattr(fk, "columns", ()) == (col.name,) and getattr(fk, "name", None) == cname
            for fk in getattr(owner, "__pg_resolved_fks__", ())
        )
    return False


def _match_unique_obj(err: object, target: Unique) -> bool:
    cname: str | None = getattr(err, "constraint_name", None)
    if not cname:
        return False
    owner, col_names = _resolve_col_names(target.col_refs)
    if not _owner_matches(err, owner) or owner is None:
        return False
    if target.name is not None:
        return cname == target.name
    tname = owner.__pg_table__
    joined = "_".join(col_names)
    return cname in {
        auto_uq_ident(tname, col_names),
        f"uq__{tname}__{joined}",
        f"{tname}_{joined}_key",
    }


def _match_check_obj(err: object, target: Check) -> bool:
    cname: str | None = getattr(err, "constraint_name", None)
    if not cname:
        return False
    if target.name is not None:
        return cname == target.name
    tname: str | None = getattr(err, "table_name", None)
    if not tname:
        return False
    expr_sql = getattr(target, "expr_sql", None) or str(getattr(target, "expr", ""))
    return cname == auto_ck_ident(tname, expr_sql)


def _match_temporal_unique(err: object, target: TemporalUnique) -> bool:
    cname: str | None = getattr(err, "constraint_name", None)
    if not cname:
        return False
    refs = target.col_refs
    if not refs:
        return False
    owner, all_names = _resolve_col_names(refs)
    if not _owner_matches(err, owner) or owner is None:
        return False
    eq_cols, range_name = all_names[:-1], all_names[-1]
    expected = target.name or auto_temporal_ident(
        owner.__pg_table__, eq_cols, range_name, is_pk=False
    )
    return cname == expected


def _match_exclude_obj(err: object, target: Exclude) -> bool:
    cname: str | None = getattr(err, "constraint_name", None)
    if not cname:
        return False
    owner: type[Table] | None = None
    pairs: list[tuple[str, str]] = []
    for elem, op in target.elements:
        if isinstance(elem, ColBase):
            if owner is None:
                owner = _col_owner(elem)
            pairs.append((elem.name, str(op)))
        else:
            pairs.append((str(elem), str(op)))
    if not _owner_matches(err, owner) or owner is None:
        return False
    using_val = str(target.using)
    expected = target.name or auto_ex_ident(owner.__pg_table__, using_val, pairs)
    return cname == expected


def _match_fk_obj(err: object, target: ForeignKey | TemporalForeignKey) -> bool:
    cname: str | None = getattr(err, "constraint_name", None)
    if not cname:
        return False
    raw_cols = getattr(target, "local_refs", ()) or getattr(target, "columns", ())
    raw_refs = getattr(target, "ref_cols", ()) or getattr(target, "ref_columns", ())
    owner, col_names = _resolve_col_names(raw_cols)
    ref_owner, ref_names = _resolve_col_names(raw_refs)
    if not _owner_matches(err, owner) or owner is None:
        return False
    if getattr(target, "name", None):
        return cname == target.name
    if ref_owner is not None:
        expected = auto_fk_ident(owner.__pg_table__, col_names, ref_owner.__pg_table__, ref_names)
        if cname == expected:
            return True
    return any(
        getattr(fk, "columns", ()) == col_names and getattr(fk, "name", None) == cname
        for fk in getattr(owner, "__pg_resolved_fks__", ())
    )


def match_pg_error_target(err: object, target: object, *, kind: str) -> bool:
    """Match a PostgresError against a constraint name, column, or constraint descriptor."""
    if isinstance(target, str):
        if kind == "not_null":
            return (
                getattr(err, "column_name", None) == target
                or getattr(err, "constraint_name", None) == target
            )
        return getattr(err, "constraint_name", None) == target
    if isinstance(target, ColBase):
        return _match_column_error(err, target, kind)
    matchers: tuple[tuple[type[object], Callable[..., bool]], ...] = (
        (Unique, _match_unique_obj),
        (Check, _match_check_obj),
        (TemporalUnique, _match_temporal_unique),
        (Exclude, _match_exclude_obj),
        (ForeignKey, _match_fk_obj),
        (TemporalForeignKey, _match_fk_obj),
    )
    for cls, fn in matchers:
        if isinstance(target, cls):
            return fn(err, target)  # ty: ignore[invalid-argument-type]
    return False
