"""Typed constraint/column matcher for `PostgresError.matches(...)`."""

from collections.abc import Callable, Sequence
from typing import Protocol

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


class _PgErrorProto(Protocol):
    schema_name: str | None
    table_name: str | None
    column_name: str | None
    constraint_name: str | None


def _owner_matches(err: _PgErrorProto, owner: type[Table] | None) -> bool:
    if owner is None:
        return True
    meta = owner.__pg_meta__
    if err.schema_name is not None and err.schema_name != meta.schema:
        return False
    return not (err.table_name is not None and err.table_name != meta.table)


def _col_owner(col: ColBase) -> type[Table] | None:
    owner = col.owner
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


def _match_column_error(err: _PgErrorProto, col: ColBase, kind: str) -> bool:
    owner = _col_owner(col)
    if not _owner_matches(err, owner):
        return False
    if kind == "not_null":
        return err.column_name == col.name
    cname = err.constraint_name
    if not cname or owner is None:
        return False
    meta = owner.__pg_meta__
    tname = meta.table
    if kind == "unique":
        candidates = {
            auto_uq_ident(tname, (col.name,)),
            auto_pk_ident(tname, (col.name,)),
            f"uq__{tname}__{col.name}",
            f"{tname}_{col.name}_key",
        }
        for uq in meta.resolved_uniques:
            if uq.columns == (col.name,) and uq.name:
                candidates.add(uq.name)
        return cname in candidates
    if kind == "fk":
        return any(fk.columns == (col.name,) and fk.name == cname for fk in meta.resolved_fks)
    return False


def _match_unique_obj(err: _PgErrorProto, target: Unique) -> bool:
    cname = err.constraint_name
    if not cname:
        return False
    owner, col_names = _resolve_col_names(target.col_refs)
    if not _owner_matches(err, owner) or owner is None:
        return False
    if target.name is not None:
        return cname == target.name
    tname = owner.__pg_meta__.table
    joined = "_".join(col_names)
    return cname in {
        auto_uq_ident(tname, col_names),
        f"uq__{tname}__{joined}",
        f"{tname}_{joined}_key",
    }


def _match_check_obj(err: _PgErrorProto, target: Check) -> bool:
    cname = err.constraint_name
    if not cname:
        return False
    if target.name is not None:
        return cname == target.name
    tname = err.table_name
    if not tname:
        return False
    return cname == auto_ck_ident(tname, target.expr_sql)


def _match_temporal_unique(err: _PgErrorProto, target: TemporalUnique) -> bool:
    cname = err.constraint_name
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
        owner.__pg_meta__.table, eq_cols, range_name, is_pk=False
    )
    return cname == expected


def _match_exclude_obj(err: _PgErrorProto, target: Exclude) -> bool:
    cname = err.constraint_name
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
    expected = target.name or auto_ex_ident(owner.__pg_meta__.table, using_val, pairs)
    return cname == expected


def _match_fk_obj(err: _PgErrorProto, target: ForeignKey | TemporalForeignKey) -> bool:
    cname = err.constraint_name
    if not cname:
        return False
    owner, col_names = _resolve_col_names(target.local_refs)
    ref_owner, ref_names = _resolve_col_names(target.ref_cols)
    if not _owner_matches(err, owner) or owner is None:
        return False
    if target.name:
        return cname == target.name
    meta = owner.__pg_meta__
    if ref_owner is not None:
        expected = auto_fk_ident(meta.table, col_names, ref_owner.__pg_meta__.table, ref_names)
        if cname == expected:
            return True
    return any(fk.columns == col_names and fk.name == cname for fk in meta.resolved_fks)


def match_pg_error_target(err: _PgErrorProto, target: object, *, kind: str) -> bool:
    """Match a PostgresError against a constraint name, column, or constraint descriptor."""
    if isinstance(target, str):
        if kind == "not_null":
            return target in (err.column_name, err.constraint_name)
        return err.constraint_name == target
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
