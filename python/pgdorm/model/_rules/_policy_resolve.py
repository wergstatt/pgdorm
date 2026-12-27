"""Row-Level Security policy resolution and `pg.policy_of(...)` delegation compiler."""

from collections.abc import Iterable
from dataclasses import replace

from pgdorm.enums import PolicyCmd
from pgdorm.model._expr import (
    MAX_PG_IDENT_BYTES,
    PolicySubqueryCheck,
    SchemaLintError,
    maybe_quote_ident,
)
from pgdorm.model._rules._ir import ResolvedForeignKey
from pgdorm.model._rules._rbac import Policy, PolicyOf, ResolvedPolicy
from pgdorm.model._rules._table_info import set_table_meta, table_info


def _validate_policy_items(base_name: str, items: object) -> list[Policy]:
    out: list[Policy] = []
    if not isinstance(items, (tuple, list)):
        if not isinstance(items, Iterable):
            raise TypeError(f"{base_name}.__policies__() must return an iterable of pg.Policy")
        items = tuple(items)
    for item in items:
        if not isinstance(item, Policy):
            raise TypeError(
                f"{base_name}.__policies__() items must be pg.Policy instances, "
                f"got {type(item).__name__}"
            )
        out.append(item)
    return out


def _collect_inherited_policies(cls: type[object]) -> list[Policy]:
    collected: list[Policy] = []
    seen_funcs: set[object] = set()
    for base in reversed(cls.__mro__):
        raw = base.__dict__.get("__policies__")
        if raw is None:
            continue
        if not isinstance(raw, classmethod):
            raise SchemaLintError(
                f"{base.__name__}.__policies__ must be declared as a `@classmethod`."
            )
        fn = raw.__func__
        if fn in seen_funcs or base.__name__ in ("Table", "TypeTable"):
            continue
        seen_funcs.add(fn)
        res = fn(cls)
        collected.extend(_validate_policy_items(base.__name__, res))
    return collected


def _find_delegation_fk(cls: type[object], delegate: PolicyOf) -> ResolvedForeignKey:
    target = delegate.target
    if target is cls:
        raise SchemaLintError(
            f"{cls.__name__}: cyclic pg.policy_of({target.__name__}) self-delegation is forbidden."
        )
    cls_meta = table_info(cls)
    parent_meta = table_info(target)
    child_tbl = cls_meta.table
    parent_tbl = parent_meta.table
    parent_schema = parent_meta.schema
    if child_tbl == parent_tbl:
        raise SchemaLintError(
            f"{cls.__name__}: pg.policy_of({target.__name__}) cannot delegate between tables "
            f"sharing unqualified name '{child_tbl}'."
        )
    fks = cls_meta.resolved_fks
    matching = [
        fk
        for fk in fks
        if len(fk.columns) == 1 and fk.ref_table == parent_tbl and fk.ref_schema == parent_schema
    ]
    if delegate.via is not None:
        via_col = delegate.via
        if via_col.owner is not cls and not issubclass(cls, via_col.owner):
            raise SchemaLintError(
                f"{cls.__name__}: pg.policy_of(..., via={via_col.name}) does not belong to "
                f"{cls.__name__}."
            )
        exact = [fk for fk in matching if fk.columns == (via_col.name,)]
        if not exact:
            raise SchemaLintError(
                f"{cls.__name__}: column '{via_col.name}' is not a foreign key referencing "
                f"{target.__name__}."
            )
        return exact[0]
    if not matching:
        raise SchemaLintError(
            f"{cls.__name__}: pg.policy_of({target.__name__}) found no foreign key to "
            f"{target.__name__}."
        )
    if len(matching) > 1:
        raise SchemaLintError(
            f"{cls.__name__}: pg.policy_of({target.__name__}) is ambiguous ({len(matching)} FKs); "
            "pass `via=cls.<fk_col>` to disambiguate."
        )
    return matching[0]


def _policy_applies_to_roles(parent_roles: tuple[str, ...], child_roles: tuple[str, ...]) -> bool:
    if not parent_roles or "PUBLIC" in parent_roles:
        return True
    if not child_roles or "PUBLIC" in child_roles:
        return False
    return set(child_roles) <= set(parent_roles)


def _policy_matches_cmd(parent_cmd: PolicyCmd, target_cmd: PolicyCmd) -> bool:
    return parent_cmd is PolicyCmd.ALL or target_cmd is PolicyCmd.ALL or parent_cmd is target_cmd


def _extract_parent_clause(pol: ResolvedPolicy, target_cmd: PolicyCmd) -> str | None:
    if target_cmd in (PolicyCmd.INSERT, PolicyCmd.UPDATE):
        return pol.with_check_sql or pol.using_sql
    return pol.using_sql


def _compile_policy_of(
    cls: type[object], child_pol: Policy, delegate: PolicyOf
) -> tuple[str, tuple[PolicySubqueryCheck, ...]]:
    fk = _find_delegation_fk(cls, delegate)
    parent = delegate.target
    cls_meta = table_info(cls)
    parent_meta = table_info(parent)
    permissive_sqls: list[str] = []
    restrictive_sqls: list[str] = []
    inherited_checks: list[PolicySubqueryCheck] = []
    for p in parent_meta.resolved_policies:
        if not _policy_matches_cmd(p.cmd, delegate.cmd):
            continue
        if not _policy_applies_to_roles(p.roles, child_pol.roles):
            continue
        clause = _extract_parent_clause(p, delegate.cmd)
        if clause is None:
            continue
        (permissive_sqls if p.permissive else restrictive_sqls).append(f"({clause})")
        inherited_checks.extend(p.subquery_checks)
    if not permissive_sqls:
        raise SchemaLintError(
            f"{cls.__name__}.{child_pol.name}: pg.policy_of({parent.__name__}, "
            f"cmd=PolicyCmd.{delegate.cmd.name}) found no matching permissive policy."
        )
    perm_expr = " OR ".join(permissive_sqls)
    combined = f"({perm_expr})" if len(permissive_sqls) > 1 else perm_expr
    if restrictive_sqls:
        combined = f"({combined}) AND {' AND '.join(restrictive_sqls)}"
    child_tbl = cls_meta.table
    parent_tbl = parent_meta.table
    parent_schema = parent_meta.schema
    qual_parent = (
        f"{maybe_quote_ident(parent_schema)}.{maybe_quote_ident(parent_tbl)}"
        if parent_schema
        else maybe_quote_ident(parent_tbl)
    )
    join_cond = (
        f"{maybe_quote_ident(parent_tbl)}.{maybe_quote_ident(fk.ref_columns[0])} = "
        f"{maybe_quote_ident(child_tbl)}.{maybe_quote_ident(fk.columns[0])}"
    )
    exists_sql = " ".join(
        (
            "EXISTS (SELECT 1 FROM",
            qual_parent,
            "WHERE",
            join_cond,
            "AND",
            f"({combined}))",
        )
    )
    parent_check = PolicySubqueryCheck(
        schema=parent_schema,
        table=parent_tbl,
        is_correlated=True,
        filtered_cols=(fk.ref_columns[0],),
    )
    return exists_sql, (parent_check, *inherited_checks)


def _validate_rls_flags(
    cls: type[object],
    *,
    effective_rls: bool,
    force_rls: bool | None,
    has_policies: bool,
    is_temp: bool,
    is_read_only: bool,
    is_sti_variant: bool,
) -> None:
    if force_rls is True and not effective_rls:
        raise SchemaLintError(f"{cls.__name__}: `force_rls=True` requires `rls=True`.")
    if effective_rls and is_temp:
        raise SchemaLintError(f"{cls.__name__}: temp tables cannot enable RLS.")
    if effective_rls and is_read_only:
        raise SchemaLintError(f"{cls.__name__}: read_only=True tables cannot enable RLS.")
    if effective_rls and is_sti_variant:
        raise SchemaLintError(f"{cls.__name__}: STI variant cannot enable RLS directly.")
    if effective_rls and not has_policies:
        raise SchemaLintError(
            f"{cls.__name__}: `rls=True` resolved 0 pg.Policy entries; declare `__policies__()`."
        )


def _build_resolved_policies(
    cls: type[object], raw_policies: list[Policy]
) -> tuple[ResolvedPolicy, ...]:
    resolved: list[ResolvedPolicy] = []
    seen_names: set[str] = set()
    for pol in raw_policies:
        trunc = pol.name[:MAX_PG_IDENT_BYTES]
        if trunc in seen_names:
            raise SchemaLintError(f"{cls.__name__}: Duplicate policy name '{pol.name}'.")
        seen_names.add(trunc)
        u_sql, wc_sql = pol.using_sql, pol.with_check_sql
        checks = list(pol.subquery_checks)
        if pol.using_delegate is not None:
            u_sql, extra = _compile_policy_of(cls, pol, pol.using_delegate)
            checks.extend(extra)
        if pol.with_check_delegate is not None:
            wc_sql, extra = _compile_policy_of(cls, pol, pol.with_check_delegate)
            checks.extend(extra)
        resolved.append(
            ResolvedPolicy(
                name=pol.name,
                cmd=pol.cmd,
                permissive=pol.permissive,
                roles=pol.roles,
                using_sql=u_sql,
                with_check_sql=wc_sql,
                using_expr=pol.using_expr,
                with_check_expr=pol.with_check_expr,
                subquery_checks=tuple(checks),
            )
        )
    return tuple(resolved)


def _check_rls_bool_args(cls: type[object], rls: bool | None, force_rls: bool | None) -> None:
    if rls is not None and not isinstance(rls, bool):
        raise TypeError(f"{cls.__name__}: `rls=` must be a bool, got {rls!r}")
    if force_rls is not None and not isinstance(force_rls, bool):
        raise TypeError(f"{cls.__name__}: `force_rls=` must be a bool, got {force_rls!r}")


def resolve_policies(
    cls: type[object],
    *,
    rls: bool | None,
    force_rls: bool | None,
    inherited_rls: bool,
    inherited_force_rls: bool,
    is_temp: bool,
    is_read_only: bool,
    is_sti_variant: bool,
) -> None:
    """Resolve RLS flags and compile all policies (including inherited & `policy_of`)."""
    _check_rls_bool_args(cls, rls, force_rls)
    if rls is False:
        if force_rls is True:
            raise SchemaLintError(f"{cls.__name__}: `force_rls=True` requires `rls=True`.")
        if cls.__dict__.get("__policies__") is not None:
            raise SchemaLintError(
                f"{cls.__name__}: cannot set `rls=False` while declaring `__policies__()`."
            )
        set_table_meta(
            cls,
            replace(table_info(cls), rls_enabled=False, rls_forced=False, resolved_policies=()),
            ("rls_enabled", "rls_forced", "resolved_policies"),
        )
        return
    raw_policies = _collect_inherited_policies(cls)
    effective_rls = bool(rls) if rls is not None else (inherited_rls or bool(raw_policies))
    _validate_rls_flags(
        cls,
        effective_rls=effective_rls,
        force_rls=force_rls,
        has_policies=bool(raw_policies),
        is_temp=is_temp,
        is_read_only=is_read_only,
        is_sti_variant=is_sti_variant,
    )
    eff_force = (
        bool(force_rls)
        if force_rls is not None
        else (inherited_force_rls if inherited_rls else effective_rls)
    )
    resolved_pols = _build_resolved_policies(cls, raw_policies)
    set_table_meta(
        cls,
        replace(
            table_info(cls),
            rls_enabled=effective_rls,
            rls_forced=eff_force if effective_rls else False,
            resolved_policies=resolved_pols,
        ),
        ("rls_enabled", "rls_forced", "resolved_policies"),
    )


__all__ = ["resolve_policies"]
