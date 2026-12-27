"""Constraint snapshot coercion and index DDL formatting helpers."""

from dataclasses import replace

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    CreateIndexDdlSpec,
    ExcludeSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._op_base import qual_table, resolve_col_ref
from pgdorm.migrate.enums import UniqueNulls
from pgdorm.model import Check, Exclude, IndexAccessMethod, InfixOpBase, Unique
from pgdorm.query._internal import CompiledDdl


def _format_create_index_sql(spec: CreateIndexDdlSpec) -> str:
    ddl = CompiledDdl.create_index(spec, if_not_exists=spec.if_not_exists)
    sql = ddl.sql
    if spec.only:
        qt = qual_table(spec.schema, spec.table)
        sql = sql.replace(f" ON {qt}", f" ON ONLY {qt}", 1)
    return sql


def _auto_ident(prefix: str, table: str, parts: tuple[str, ...]) -> str:
    bare = table.split(".", 1)[-1]
    return f"{prefix}__{bare}__{'_'.join(parts)}"[:63]


def _coerce_check(table: str, raw: object, name: str | None) -> CheckSnapshot:
    if isinstance(raw, CheckSnapshot):
        return replace(raw, name=name) if name else raw
    if isinstance(raw, Check):
        ck_name = name or raw.name or _auto_ident("ck", table, ("check",))
        return CheckSnapshot(name=ck_name, expr_sql=raw.expr_sql, enforced=raw.enforced)
    raise TypeError(f"Expected CheckSnapshot or pg.Check, got {type(raw).__name__}")


def _coerce_unique(table: str, raw: object, name: str | None) -> UniqueSnapshot:
    if isinstance(raw, UniqueSnapshot):
        return replace(raw, name=name) if name else raw
    if isinstance(raw, Unique):
        cols = tuple(resolve_col_ref(c, table_ref=table) for c in raw.col_refs)
        nnd = raw.nulls is UniqueNulls.NOT_DISTINCT
        uq_name = name or raw.name or _auto_ident("uq", table, cols)
        return UniqueSnapshot(name=uq_name, columns=cols, nulls_not_distinct=nnd)
    raise TypeError(f"Expected UniqueSnapshot or pg.Unique, got {type(raw).__name__}")


def _coerce_exclude(table: str, raw: object, name: str | None) -> ExcludeSnapshot:
    if isinstance(raw, ExcludeSnapshot):
        return replace(raw, name=name) if name else raw
    if not isinstance(raw, Exclude):
        raise TypeError(f"Expected ExcludeSnapshot or pg.Exclude, got {type(raw).__name__}")
    elems = tuple(
        (resolve_col_ref(c, table_ref=table), op.symbol if isinstance(op, InfixOpBase) else str(op))
        for c, op in raw.elements
    )
    using = raw.using.name if isinstance(raw.using, IndexAccessMethod) else raw.using.value
    ex_name = name or raw.name or _auto_ident("ex", table, tuple(c for c, _ in elems))
    return ExcludeSnapshot(name=ex_name, using=using, elements=elems, where_sql=raw.where_sql)
