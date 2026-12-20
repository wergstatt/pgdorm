"""Constraint, index, metadata, RLS, and RBAC snapshot mutators for migration replay."""

from collections.abc import Sequence
from dataclasses import replace
from typing import assert_never

from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.migrate._catalog import TableSnapshot
from pgdorm.migrate._plan._op_base import as_str, split_table
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddExclude,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterConstraintEnforced,
    AlterDefaultPrivileges,
    CreateIndex,
    CreatePolicy,
    CreateRole,
    DisableRls,
    DropConstraint,
    DropIndex,
    DropPolicy,
    EnableRls,
    ForceRls,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    RenameConstraint,
    RenameIndex,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
    SetComment,
    SyncTypeTable,
    ValidateConstraint,
)
from pgdorm.migrate._plan._replay_state import GrantKey, ReplayState, upsert_named
from pgdorm.migrate.enums import GrantTargetKind

_TABLE_ALL_PRIVS: frozenset[Privilege] = frozenset(
    {
        Privilege.SELECT,
        Privilege.INSERT,
        Privilege.UPDATE,
        Privilege.DELETE,
        Privilege.TRUNCATE,
        Privilege.REFERENCES,
        Privilege.TRIGGER,
    }
)
_SEQ_ALL_PRIVS: frozenset[Privilege] = frozenset(
    {Privilege.USAGE, Privilege.SELECT, Privilege.UPDATE}
)

type ConstraintOp = (
    AddForeignKey
    | AddCheck
    | AddUnique
    | AddPrimaryKey
    | AddTemporalConstraint
    | AddExclude
    | AlterConstraintEnforced
    | ValidateConstraint
    | DropConstraint
    | RenameConstraint
)
type IndexMetaOp = (
    CreateIndex
    | DropIndex
    | RenameIndex
    | SetComment
    | SyncTypeTable
    | EnableRls
    | ForceRls
    | DisableRls
    | CreatePolicy
    | DropPolicy
)
type RbacOp = (
    CreateRole
    | GrantSchema
    | RevokeSchema
    | GrantTable
    | RevokeTable
    | GrantSchemaSequences
    | RevokeSchemaSequences
    | AlterDefaultPrivileges
)


def _expand_privs(privs: Sequence[Privilege], *, target_kind: GrantTargetKind) -> set[Privilege]:
    out: set[Privilege] = set()
    for p in privs:
        if p is Privilege.ALL:
            if target_kind in (GrantTargetKind.TABLE, GrantTargetKind.DEFAULT_TABLES):
                out.update(_TABLE_ALL_PRIVS)
            else:
                out.update(_SEQ_ALL_PRIVS)
        else:
            out.add(p)
    return out


def _drop_constraint(tbl: TableSnapshot, op: DropConstraint) -> TableSnapshot:
    if op._is_pk_name(tbl.primary_key_name):
        return replace(
            tbl,
            columns=tuple(replace(c, primary_key=False) for c in tbl.columns),
            primary_key_columns=(),
            primary_key_name=None,
        )
    return replace(
        tbl,
        foreign_keys=tuple(fk for fk in tbl.foreign_keys if fk.name != op.name),
        unique_constraints=tuple(u for u in tbl.unique_constraints if u.name != op.name),
        checks=tuple(ck for ck in tbl.checks if ck.name != op.name),
        temporal_constraints=tuple(tc for tc in tbl.temporal_constraints if tc.name != op.name),
        excludes=tuple(ex for ex in tbl.excludes if ex.name != op.name),
    )


def _rename_constraint(tbl: TableSnapshot, op: RenameConstraint) -> TableSnapshot:
    def ren(n: str) -> str:
        return op.new_name if n == op.old_name else n

    return replace(
        tbl,
        primary_key_name=ren(tbl.primary_key_name) if tbl.primary_key_name is not None else None,
        columns=tuple(
            replace(c, not_null_constraint=ren(c.not_null_constraint))
            if c.not_null_constraint is not None
            else c
            for c in tbl.columns
        ),
        foreign_keys=tuple(replace(fk, name=ren(fk.name)) for fk in tbl.foreign_keys),
        unique_constraints=tuple(replace(u, name=ren(u.name)) for u in tbl.unique_constraints),
        checks=tuple(replace(ck, name=ren(ck.name)) for ck in tbl.checks),
        temporal_constraints=tuple(
            replace(tc, name=ren(tc.name)) for tc in tbl.temporal_constraints
        ),
        excludes=tuple(replace(ex, name=ren(ex.name)) for ex in tbl.excludes),
    )


def _mutate_constraint(tbl: TableSnapshot, op: ConstraintOp) -> TableSnapshot:
    match op:
        case DropConstraint():
            updated = _drop_constraint(tbl, op)
        case RenameConstraint():
            updated = _rename_constraint(tbl, op)
        case AddForeignKey():
            updated = replace(tbl, foreign_keys=upsert_named(tbl.foreign_keys, op.fk))
        case AddCheck():
            updated = replace(tbl, checks=upsert_named(tbl.checks, op.check))
        case AddUnique():
            updated = replace(
                tbl, unique_constraints=upsert_named(tbl.unique_constraints, op.unique)
            )
        case AddPrimaryKey():
            pk_cols = op._col_strs()
            pk_set = set(pk_cols)
            cols = tuple(replace(c, primary_key=c.name in pk_set) for c in tbl.columns)
            updated = replace(
                tbl, columns=cols, primary_key_columns=pk_cols, primary_key_name=op.name
            )
        case AddTemporalConstraint():
            updated = replace(
                tbl, temporal_constraints=upsert_named(tbl.temporal_constraints, op.temporal)
            )
        case AddExclude():
            updated = replace(tbl, excludes=upsert_named(tbl.excludes, op.exclude))
        case AlterConstraintEnforced():
            updated = replace(
                tbl,
                foreign_keys=tuple(
                    replace(fk, enforced=op.enforced) if fk.name == op.name else fk
                    for fk in tbl.foreign_keys
                ),
                checks=tuple(
                    replace(ck, enforced=op.enforced) if ck.name == op.name else ck
                    for ck in tbl.checks
                ),
            )
        case ValidateConstraint():
            updated = replace(
                tbl,
                columns=tuple(
                    replace(c, not_null_validated=True) if c.not_null_constraint == op.name else c
                    for c in tbl.columns
                ),
                foreign_keys=tuple(
                    replace(fk, validated=True) if fk.name == op.name else fk
                    for fk in tbl.foreign_keys
                ),
                checks=tuple(
                    replace(ck, validated=True) if ck.name == op.name else ck for ck in tbl.checks
                ),
            )
        case _ as unreachable:  # pragma: no cover - exhaustive ConstraintOp union
            assert_never(unreachable)
    return updated


def apply_constraint_op(state: ReplayState, op: ConstraintOp) -> None:
    eff, bare = split_table(op._table_str(), state.default_schema, getattr(op, "schema", None))
    tbl = state.require_table(eff, bare, op_kind=op.op_kind)
    state.tables[(eff, bare)] = _mutate_constraint(tbl, op)


def _mutate_index_or_meta(tbl: TableSnapshot, op: IndexMetaOp) -> TableSnapshot:
    match op:
        case CreateIndex():
            updated = replace(tbl, indexes=upsert_named(tbl.indexes, op.index))
        case DropIndex():
            updated = replace(
                tbl,
                indexes=tuple(ix for ix in tbl.indexes if ix.name != op.name),
                unmanaged_indexes=tuple(ix for ix in tbl.unmanaged_indexes if ix.name != op.name),
            )
        case RenameIndex():
            updated = replace(
                tbl,
                indexes=tuple(
                    replace(ix, name=op.new_name) if ix.name == op.old_name else ix
                    for ix in tbl.indexes
                ),
            )
        case SetComment():
            updated = replace(tbl, comment=op.comment)
        case SyncTypeTable():
            merged = dict(op.seeds) if op.prune else {**dict(tbl.type_seeds), **dict(op.seeds)}
            updated = replace(tbl, type_seeds=tuple(sorted(merged.items())))
        case EnableRls():
            updated = replace(tbl, rls_enabled=True, rls_forced=tbl.rls_forced or op.force)
        case ForceRls():
            updated = replace(tbl, rls_forced=op.force)
        case DisableRls():
            updated = replace(
                tbl, rls_enabled=False, rls_forced=False if op.no_force else tbl.rls_forced
            )
        case CreatePolicy():
            updated = replace(tbl, policies=upsert_named(tbl.policies, op.policy))
        case DropPolicy():
            updated = replace(tbl, policies=tuple(p for p in tbl.policies if p.name != op.name))
        case _ as unreachable:  # pragma: no cover - exhaustive IndexMetaOp union
            assert_never(unreachable)
    return updated


def apply_index_or_meta_op(state: ReplayState, op: IndexMetaOp) -> None:
    eff, bare = split_table(op._table_str(), state.default_schema, getattr(op, "schema", None))
    if isinstance(op, SetComment) and op.column is not None:
        state.update_col(
            eff, bare, as_str(op.column), op_kind=op.op_kind, updates={"comment": op.comment}
        )
        return
    tbl = state.require_table(eff, bare, op_kind=op.op_kind)
    state.tables[(eff, bare)] = _mutate_index_or_meta(tbl, op)


def _apply_grant_delta(
    state: ReplayState, *, key: GrantKey, privileges: Sequence[Privilege], revoke: bool
) -> None:
    expanded = _expand_privs(privileges, target_kind=key[1])
    if revoke:
        state.grants[key].difference_update(expanded)
        if not state.grants[key]:
            state.grants.pop(key, None)
    else:
        state.grants[key].update(expanded)


def apply_rbac_op(state: ReplayState, op: RbacOp) -> None:
    if isinstance(op, CreateRole):
        state.roles.add(as_str(op.name))
        return
    role = as_str(op.role)
    if isinstance(op, (GrantSchema, RevokeSchema)):
        key: GrantKey = (role, GrantTargetKind.SCHEMA, op.schema, None)
        revoke = isinstance(op, RevokeSchema)
    elif isinstance(op, (GrantTable, RevokeTable)):
        eff, bare = split_table(op._table_str(), state.default_schema, op.schema)
        key = (role, GrantTargetKind.TABLE, eff, bare)
        revoke = isinstance(op, RevokeTable)
    elif isinstance(op, (GrantSchemaSequences, RevokeSchemaSequences)):
        key = (role, GrantTargetKind.SEQUENCES, op.schema, None)
        revoke = isinstance(op, RevokeSchemaSequences)
    else:
        kind = (
            GrantTargetKind.DEFAULT_TABLES
            if op.object_kind is DefaultPrivilegeObject.TABLES
            else GrantTargetKind.DEFAULT_SEQUENCES
        )
        key = (role, kind, op.schema, None)
        revoke = op.revoke
    _apply_grant_delta(state, key=key, privileges=op.privileges, revoke=revoke)
