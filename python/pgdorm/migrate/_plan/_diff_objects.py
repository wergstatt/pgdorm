"""Constraint, index, and RLS/policy signature diffing helpers."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    IndexSnapshot,
    PolicySnapshot,
    TableSnapshot,
    clamp_pg_ident,
    normalize_opclass,
    normalize_sql_sig,
    normalize_storage_param_value,
)
from pgdorm.migrate._plan._op_base import index_include, index_opclasses, normalize_index_order
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddExclude,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterConstraintEnforced,
    CreateIndex,
    CreatePolicy,
    DisableRls,
    DropConstraint,
    DropIndex,
    DropPolicy,
    EnableRls,
    ForceRls,
    MigrationOp,
    RenameConstraint,
    RenameIndex,
    ValidateConstraint,
)
from pgdorm.migrate.enums import ConstraintKind
from pgdorm.model import auto_pk_ident

type _FkSig = tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, bool, bool, bool]
type _ExcludeSig = tuple[str, tuple[tuple[str, str], ...], str | None]
type _IdxSig = tuple[
    tuple[str, ...],
    tuple[str, ...],
    bool,
    bool,
    str | None,
    str,
    tuple[str | None, ...],
    tuple[str, ...],
    tuple[str | None, ...],
    tuple[tuple[str, str], ...],
]


def _fk_sig(fk: FkSnapshot, default_schema: str) -> _FkSig:
    return (
        fk.columns,
        fk.ref_schema or default_schema,
        fk.ref_table,
        fk.ref_columns,
        (fk.on_delete or "").upper() or None,
        fk.deferrable,
        fk.initially_deferred,
        fk.period,
    )


def _exclude_sig(ex: ExcludeSnapshot) -> _ExcludeSig:
    return (ex.using.lower(), ex.elements, normalize_sql_sig(ex.where_sql))


def _check_sig(chk: CheckSnapshot) -> str:
    return normalize_sql_sig(chk.expr_sql) or chk.expr_sql


def _index_sig(
    idx: IndexSnapshot,
    *,
    table_schema: str = "public",
    extra_schemas: frozenset[str] = frozenset(),
) -> _IdxSig:
    raw_exprs = tuple(normalize_sql_sig(e) for e in idx.exprs)
    exprs = raw_exprs if any(e is not None for e in raw_exprs) else ()
    cols = tuple(
        "" if (i < len(exprs) and exprs[i] is not None) else c for i, c in enumerate(idx.columns)
    )
    raw_orders = tuple(normalize_index_order(o).value for o in idx.column_orders)
    orders = raw_orders if any(raw_orders) else ()
    storage = tuple(
        sorted((k.lower(), normalize_storage_param_value(v)) for k, v in idx.storage_params)
    )
    raw_ocs = index_opclasses(idx)
    norm_ocs = tuple(
        normalize_opclass(oc, table_schema=table_schema, extra_schemas=extra_schemas)
        for oc in raw_ocs
    )
    return (
        cols,
        orders,
        idx.unique,
        idx.nulls_not_distinct,
        normalize_sql_sig(idx.where_sql),
        idx.using.lower(),
        norm_ocs if any(norm_ocs) else (),
        index_include(idx),
        exprs,
        storage,
    )


def _policy_sig(
    pol: PolicySnapshot,
) -> tuple[bool, str, tuple[str, ...], str | None, str | None]:
    norm = {"PUBLIC" if r.upper() == "PUBLIC" else r for r in pol.roles if r}
    roles = ("PUBLIC",) if (not norm or "PUBLIC" in norm) else tuple(sorted(norm))
    return (
        pol.permissive,
        pol.cmd.upper(),
        roles,
        normalize_sql_sig(pol.using_sql),
        normalize_sql_sig(pol.with_check_sql),
    )


def _diff_table_rls(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    if not cur.rls_enabled and des.rls_enabled:
        ops.append(EnableRls(table=tname, force=des.rls_forced))
    elif cur.rls_enabled and not des.rls_enabled:
        ops.append(DisableRls(table=tname, no_force=cur.rls_forced))
    elif cur.rls_forced != des.rls_forced:
        ops.append(ForceRls(table=tname, force=des.rls_forced))

    cur_by_name = {p.name: p for p in cur.policies}
    des_by_name = {p.name: p for p in des.policies}
    canon_by_name = {p.name: p for p in (canon_des or des).policies}
    for name in sorted(set(cur_by_name) - set(des_by_name)):
        ops.append(DropPolicy(table=tname, name=name))
    for name in sorted(set(des_by_name) - set(cur_by_name)):
        ops.append(CreatePolicy.from_snapshot(tname, des_by_name[name]))
    for name in sorted(set(cur_by_name) & set(des_by_name)):
        cur_p, des_p = cur_by_name[name], des_by_name[name]
        if _policy_sig(cur_p) not in (_policy_sig(des_p), _policy_sig(canon_by_name[name])):
            ops.extend(
                (DropPolicy(table=tname, name=name), CreatePolicy.from_snapshot(tname, des_p))
            )
    return ops


def diff_table_indexes(
    tname: str,
    cur_valid_indexes: list[IndexSnapshot],
    des: TableSnapshot,
    *,
    dropped_col_names: set[str],
    is_part: bool,
    schema: str = "public",
    extra_schemas: frozenset[str] = frozenset(),
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    des_by_name = {i.name: i for i in des.indexes}
    cmp_indexes = canon_des.indexes if canon_des is not None else des.indexes
    cur_idx_by_sig = {
        _index_sig(i, table_schema=schema, extra_schemas=extra_schemas): i
        for i in cur_valid_indexes
    }
    des_idx_by_sig = {
        _index_sig(i, table_schema=schema, extra_schemas=extra_schemas): des_by_name.get(i.name, i)
        for i in cmp_indexes
    }
    for sig, idx in cur_idx_by_sig.items():
        if sig not in des_idx_by_sig:
            if not (set(idx.columns) & dropped_col_names):
                ops.append(DropIndex(table=tname, name=idx.name, partitioned=is_part))
        elif idx.name != (des_name := des_idx_by_sig[sig].name):
            ops.append(RenameIndex(table=tname, old_name=idx.name, new_name=des_name))
    ops.extend(
        CreateIndex(table=tname, index=idx, partitioned=is_part)
        for sig, idx in des_idx_by_sig.items()
        if sig not in cur_idx_by_sig
    )
    return ops


def _rename_and_validate(
    tname: str,
    old_name: str,
    new_name: str,
    *,
    validated: bool,
    cur_enforced: bool = True,
    des_enforced: bool = True,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    if old_name != new_name:
        ops.append(RenameConstraint(table=tname, old_name=old_name, new_name=new_name))
    if cur_enforced != des_enforced:
        ops.append(AlterConstraintEnforced(table=tname, name=new_name, enforced=des_enforced))
    elif des_enforced and not validated:
        ops.append(ValidateConstraint(table=tname, name=new_name))
    return ops


def _diff_primary_key(
    tname: str, cur: TableSnapshot, des: TableSnapshot, preserved: frozenset[str]
) -> list[MigrationOp]:
    if any(tc.is_primary_key for tc in (*cur.temporal_constraints, *des.temporal_constraints)):
        return []
    cur_pk, des_pk = cur.pk_columns(), des.pk_columns()
    if cur_pk == des_pk:
        des_pk_name = des.primary_key_name or (auto_pk_ident(des.name, des_pk) if des_pk else None)
        if cur_pk and cur.primary_key_name and des_pk_name and cur.primary_key_name != des_pk_name:
            return [
                RenameConstraint(table=tname, old_name=cur.primary_key_name, new_name=des_pk_name)
            ]
        return []
    ops: list[MigrationOp] = []
    if cur_pk:
        pk_name = cur.primary_key_name or clamp_pg_ident(f"{cur.name}_pkey")
        if pk_name not in preserved:
            ops.append(DropConstraint(table=tname, name=pk_name, constraint_kind=ConstraintKind.PK))
    if des_pk:
        ops.append(
            AddPrimaryKey(
                table=tname,
                name=des.primary_key_name or auto_pk_ident(des.name, des_pk),
                columns=des_pk,
            )
        )
    return ops


class _NamedSnapshot(Protocol):
    @property
    def name(self) -> str: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _SigDiffSpec[T: _NamedSnapshot, S]:
    sig_fn: Callable[[T], S]
    kind: ConstraintKind
    add_fn: Callable[[T], MigrationOp]
    match_fn: Callable[[T, T], list[MigrationOp]]


def _diff_by_sig[T: _NamedSnapshot, S](
    tname: str,
    cur_items: Sequence[T],
    des_items: Sequence[T],
    *,
    preserved: frozenset[str],
    spec: _SigDiffSpec[T, S],
    cmp_items: Sequence[T] | None = None,
) -> list[MigrationOp]:
    des_by_name = {x.name: x for x in des_items}
    cur_by_sig = {spec.sig_fn(x): x for x in cur_items}
    des_by_sig = {spec.sig_fn(x): des_by_name.get(x.name, x) for x in (cmp_items or des_items)}
    ops: list[MigrationOp] = []
    for sig, cur_x in cur_by_sig.items():
        if sig in des_by_sig:
            ops.extend(spec.match_fn(cur_x, des_by_sig[sig]))
        elif cur_x.name not in preserved:
            ops.append(DropConstraint(table=tname, name=cur_x.name, constraint_kind=spec.kind))
    ops.extend(spec.add_fn(des_x) for sig, des_x in des_by_sig.items() if sig not in cur_by_sig)
    return ops


def _rename_only(tname: str, old_name: str, new_name: str) -> list[MigrationOp]:
    return (
        [RenameConstraint(table=tname, old_name=old_name, new_name=new_name)]
        if old_name != new_name
        else []
    )


def _diff_named_checks(
    tname: str,
    cur_by_name: dict[str, CheckSnapshot],
    des_by_name: dict[str, CheckSnapshot],
    canon_by_name: dict[str, CheckSnapshot],
) -> tuple[list[MigrationOp], set[str]]:
    ops: list[MigrationOp] = []
    matched: set[str] = set()
    for name, cur_chk in cur_by_name.items():
        if name not in des_by_name:
            continue
        des_chk = des_by_name[name]
        matched.add(name)
        if _check_sig(cur_chk) not in (_check_sig(des_chk), _check_sig(canon_by_name[name])) or (
            cur_chk.enforced != des_chk.enforced
        ):
            ops.extend(
                (
                    DropConstraint(table=tname, name=name, constraint_kind=ConstraintKind.CHECK),
                    AddCheck(table=tname, check=des_chk),
                )
            )
        elif des_chk.enforced and not cur_chk.validated:
            ops.append(ValidateConstraint(table=tname, name=name))
    return ops, matched


def _diff_checks(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    canon_des: TableSnapshot | None,
    preserved: frozenset[str],
) -> list[MigrationOp]:
    # Match CHECKs by name first so expression edits with a stable name (including STI
    # auto-generated `chk_<table>_<disc>_variants`) always emit DropConstraint + AddCheck.
    canon_by_name = {c.name: c for c in (canon_des or des).checks}
    ops, matched = _diff_named_checks(
        tname, {c.name: c for c in cur.checks}, {c.name: c for c in des.checks}, canon_by_name
    )
    rem_cur = [c for c in cur.checks if c.name not in matched]
    rem_des = [c for c in des.checks if c.name not in matched]
    rem_des_by_sig: dict[str, CheckSnapshot] = {}
    for c in rem_des:
        rem_des_by_sig.setdefault(_check_sig(c), c)
        rem_des_by_sig.setdefault(_check_sig(canon_by_name[c.name]), c)
    rem_cur_sigs = {_check_sig(c) for c in rem_cur}
    for chk in rem_cur:
        if (des_chk := rem_des_by_sig.get(_check_sig(chk))) is not None:
            if chk.enforced != des_chk.enforced:
                ops.extend(
                    (
                        DropConstraint(
                            table=tname, name=chk.name, constraint_kind=ConstraintKind.CHECK
                        ),
                        AddCheck(table=tname, check=des_chk),
                    )
                )
            else:
                ops.extend(
                    _rename_and_validate(
                        tname,
                        chk.name,
                        des_chk.name,
                        validated=chk.validated,
                        cur_enforced=chk.enforced,
                        des_enforced=des_chk.enforced,
                    )
                )
        elif chk.name not in preserved:
            ops.append(
                DropConstraint(table=tname, name=chk.name, constraint_kind=ConstraintKind.CHECK)
            )
    ops.extend(
        AddCheck(table=tname, check=chk)
        for chk in rem_des
        if not ({_check_sig(chk), _check_sig(canon_by_name[chk.name])} & rem_cur_sigs)
    )
    return ops


def diff_table_constraints(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str,
    canon_des: TableSnapshot | None = None,
    is_part: bool = False,
) -> list[MigrationOp]:
    preserved = frozenset(des.preserved_constraints)
    return [
        *_diff_primary_key(tname, cur, des, preserved),
        *_diff_by_sig(
            tname,
            cur.foreign_keys,
            des.foreign_keys,
            preserved=preserved,
            spec=_SigDiffSpec(
                sig_fn=lambda f: _fk_sig(f, schema),
                kind=ConstraintKind.FK,
                add_fn=lambda f: AddForeignKey(table=tname, fk=f),
                match_fn=lambda old, new: _rename_and_validate(
                    tname,
                    old.name,
                    new.name,
                    validated=old.validated,
                    cur_enforced=old.enforced,
                    des_enforced=new.enforced,
                ),
            ),
        ),
        *_diff_by_sig(
            tname,
            cur.unique_constraints,
            des.unique_constraints,
            preserved=preserved,
            spec=_SigDiffSpec(
                sig_fn=lambda u: (u.columns, u.nulls_not_distinct),
                kind=ConstraintKind.UNIQUE,
                add_fn=lambda u: AddUnique(table=tname, unique=u, transactional_only=is_part),
                match_fn=lambda old, new: _rename_only(tname, old.name, new.name),
            ),
        ),
        *_diff_checks(tname, cur, des, canon_des, preserved),
        *_diff_by_sig(
            tname,
            cur.temporal_constraints,
            des.temporal_constraints,
            preserved=preserved,
            spec=_SigDiffSpec(
                sig_fn=lambda t: (t.columns, t.range_column, t.is_primary_key),
                kind=ConstraintKind.TEMPORAL,
                add_fn=lambda t: AddTemporalConstraint(table=tname, temporal=t),
                match_fn=lambda old, new: _rename_only(tname, old.name, new.name),
            ),
        ),
        *_diff_by_sig(
            tname,
            cur.excludes,
            des.excludes,
            preserved=preserved,
            cmp_items=canon_des.excludes if canon_des is not None else None,
            spec=_SigDiffSpec(
                sig_fn=_exclude_sig,
                kind=ConstraintKind.EXCLUDE,
                add_fn=lambda ex: AddExclude(table=tname, exclude=ex),
                match_fn=lambda old, new: _rename_only(tname, old.name, new.name),
            ),
        ),
    ]
