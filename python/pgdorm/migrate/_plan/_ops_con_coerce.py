"""Constraint snapshot coercion and index DDL formatting helpers."""

from collections.abc import Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    CreateIndexDdlSpec,
    ExcludeSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._op_base import resolve_col_ref
from pgdorm.migrate.enums import UniqueNulls
from pgdorm.query._internal import CompiledDdl


def _format_create_index_sql(spec: CreateIndexDdlSpec) -> str:
    ddl = CompiledDdl.create_index(spec, if_not_exists=spec.if_not_exists)
    sql = ddl.sql
    if spec.only:
        sql = sql.replace(" ON ", " ON ONLY ", 1)
    return sql


def _auto_ident(prefix: str, table: str, parts: tuple[str, ...]) -> str:
    bare = table.split(".", 1)[-1]
    return f"{prefix}__{bare}__{'_'.join(parts)}"[:63]


def _coerce_check(table: str, raw: object, name: str | None) -> CheckSnapshot:
    if isinstance(raw, CheckSnapshot):
        return replace(raw, name=name) if name else raw
    if type(raw).__name__ == "Check" and hasattr(raw, "expr_sql"):
        expr_sql = str(getattr(raw, "expr_sql", ""))
        raw_name = getattr(raw, "name", None)
        ck_name = (
            name or (str(raw_name) if raw_name else None) or _auto_ident("ck", table, ("check",))
        )
        return CheckSnapshot(
            name=ck_name, expr_sql=expr_sql, enforced=bool(getattr(raw, "enforced", True))
        )
    raise TypeError(f"Expected CheckSnapshot or pg.Check, got {type(raw).__name__}")


def _coerce_unique(table: str, raw: object, name: str | None) -> UniqueSnapshot:
    if isinstance(raw, UniqueSnapshot):
        return replace(raw, name=name) if name else raw
    if type(raw).__name__ == "Unique" and (hasattr(raw, "col_refs") or hasattr(raw, "columns")):
        raw_cols = getattr(raw, "col_refs", None) or getattr(raw, "columns", ())
        cols = tuple(resolve_col_ref(c, table_ref=table) for c in raw_cols)
        nulls = getattr(raw, "nulls", None)
        nnd = nulls is UniqueNulls.NOT_DISTINCT or bool(getattr(raw, "nulls_not_distinct", False))
        raw_name = getattr(raw, "name", None)
        uq_name = name or (str(raw_name) if raw_name else None) or _auto_ident("uq", table, cols)
        return UniqueSnapshot(name=uq_name, columns=cols, nulls_not_distinct=nnd)
    raise TypeError(f"Expected UniqueSnapshot or pg.Unique, got {type(raw).__name__}")


def _coerce_exclude_where(raw: object) -> str | None:
    where_sql = getattr(raw, "where_sql", None)
    if where_sql is not None:
        return str(where_sql)
    where_obj = getattr(raw, "where", None)
    to_ddl = getattr(where_obj, "to_ddl_sql", None) if where_obj is not None else None
    return str(to_ddl()) if callable(to_ddl) else None


def _coerce_exclude(table: str, raw: object, name: str | None) -> ExcludeSnapshot:
    if isinstance(raw, ExcludeSnapshot):
        return replace(raw, name=name) if name else raw
    if type(raw).__name__ != "Exclude" or not hasattr(raw, "elements"):
        raise TypeError(f"Expected ExcludeSnapshot or pg.Exclude, got {type(raw).__name__}")
    raw_elems: Sequence[tuple[object, object]] = getattr(raw, "elements", ())
    elems = tuple(
        (resolve_col_ref(c, table_ref=table), str(getattr(op, "op", op))) for c, op in raw_elems
    )
    using_raw = getattr(raw, "using", "gist")
    using = (
        str(getattr(using_raw, "name", using_raw))
        if type(using_raw).__name__ == "IndexAccessMethod"
        else str(getattr(using_raw, "value", using_raw))
    )
    raw_name = getattr(raw, "name", None)
    ex_name = (
        name
        or (str(raw_name) if raw_name else None)
        or _auto_ident("ex", table, tuple(c for c, _ in elems))
    )
    return ExcludeSnapshot(
        name=ex_name, using=using, elements=elems, where_sql=_coerce_exclude_where(raw)
    )
