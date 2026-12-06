from enum import Enum

from pgdorm.model._auto_ident import auto_ck_ident, auto_ix_ident
from pgdorm.model._constraints import StiVariantInfo
from pgdorm.model._ir_specs import ResolvedCheck, ResolvedIndex
from pgdorm.model._rules import InheritanceTableCls, format_sql_literal
from pgdorm.model._types import TableRef


def _variant_literal[TableClsT: TableRef](
    sti_root: InheritanceTableCls[TableClsT], info: StiVariantInfo[TableClsT]
) -> tuple[str, str]:
    variant: Enum = info.variant
    disc_ty = sti_root.__pg_columns__[info.discriminator_col].pg_type
    return info.discriminator_col, format_sql_literal(variant, disc_ty)


def scoped_variant_constraints[TableClsT: TableRef](
    sti_root: InheritanceTableCls[TableClsT],
    variant_cls: InheritanceTableCls[TableClsT],
    info: StiVariantInfo[TableClsT],
) -> tuple[list[ResolvedCheck], list[ResolvedIndex]]:
    """Scope a variant's CHECKs and UNIQUEs to its own rows of the shared single table.

    Sibling variants live in the same physical table, so an unscoped rule would also bind their
    rows: checks become `disc <> v OR (...)` and uniques partial unique indexes `WHERE disc = v`.
    """
    disc, lit = _variant_literal(sti_root, info)
    table = sti_root.__pg_table__
    checks = []
    for ck in variant_cls.__pg_resolved_checks__:
        expr_sql = f"{disc} <> {lit} OR ({ck.expr_sql})"
        checks.append(
            ResolvedCheck(
                name=auto_ck_ident(table, expr_sql), expr_sql=expr_sql, enforced=ck.enforced
            )
        )

    where_sql = f"{disc} = {lit}"
    unique_sets: list[tuple[tuple[str, ...], bool]] = [
        (uq.columns, uq.nulls_not_distinct) for uq in variant_cls.__pg_resolved_uniques__
    ]
    own_cols = sti_root.__pg_variant_own_cols__.get(info.variant, ())
    unique_sets.extend(
        ((c,), variant_cls.__pg_columns__[c].nulls_not_distinct)
        for c in own_cols
        if variant_cls.__pg_columns__[c].unique
    )
    indexes = [
        ResolvedIndex(
            name=auto_ix_ident(table, cols, unique=True, where_sql=where_sql),
            columns=cols,
            unique=True,
            nulls_not_distinct=nnd,
            where_sql=where_sql,
        )
        for cols, nnd in unique_sets
    ]
    return checks, indexes
