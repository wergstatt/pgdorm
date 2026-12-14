from enum import Enum

from pgdorm.model._auto_ident import auto_ck_ident
from pgdorm.model._constraints import DiscriminatedRootInfo, DiscriminatorSpec
from pgdorm.model._ir_specs import ResolvedCheck
from pgdorm.model._rules import InheritanceTableCls, format_sql_literal
from pgdorm.model._types import TableRef


def _parent_discriminator[TableClsT: TableRef](
    parent: InheritanceTableCls[TableClsT],
) -> tuple[str, DiscriminatorSpec] | None:
    if isinstance(inh := parent.__pg_inheritance__, DiscriminatedRootInfo):
        return (inh.discriminator_col, inh.discriminator_spec)
    return None


def _variant_in_check(table: str, disc: str, disc_ty: str, variants: list[Enum]) -> ResolvedCheck:
    lits = ", ".join(format_sql_literal(v, disc_ty) for v in variants)
    expr_sql = f'"{disc}" IN ({lits})'
    return ResolvedCheck(name=auto_ck_ident(table, expr_sql), expr_sql=expr_sql)


def _sti_variant_checks[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT], disc: str, disc_ty: str
) -> list[ResolvedCheck]:
    all_variant_cols = list(
        dict.fromkeys(c for v_cols in cls.__pg_variant_own_cols__.values() for c in v_cols)
    )
    out: list[ResolvedCheck] = []
    for v_member in cls.__pg_variants__:
        own_set = set(cls.__pg_variant_own_cols__.get(v_member, ()))
        req_cols = cls.__pg_variant_required_cols__.get(v_member, ())
        clauses = [f'"{c}" IS NOT NULL' for c in req_cols] + [
            f'"{c}" IS NULL' for c in all_variant_cols if c not in own_set
        ]
        if clauses:  # pragma: no branch
            lit = format_sql_literal(v_member, disc_ty)
            expr_sql = f'"{disc}" <> {lit} OR ({" AND ".join(clauses)})'
            out.append(
                ResolvedCheck(name=auto_ck_ident(cls.__pg_table__, expr_sql), expr_sql=expr_sql)
            )
    out.append(_variant_in_check(cls.__pg_table__, disc, disc_ty, list(cls.__pg_variants__)))
    return out


def build_inheritance_checks[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
) -> list[ResolvedCheck]:
    checks = list(cls.__pg_resolved_checks__)
    disc_info = _parent_discriminator(cls)
    if disc_info is None:
        return checks
    disc, _ = disc_info
    disc_ty = cls.__pg_columns__[disc].pg_type
    if cls.__pg_variants__:
        checks.extend(_sti_variant_checks(cls, disc, disc_ty))
    return checks
