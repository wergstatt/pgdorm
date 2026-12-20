"""State container and per-op snapshot mutators for deterministic migration replay."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Protocol

from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    MigrationError,
    TableSnapshot,
    normalize_pg_type,
)
from pgdorm.migrate._plan._op_base import as_str, split_table
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddColumn,
    AddExclude,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterColumnExpression,
    AlterColumnType,
    AlterConstraintEnforced,
    AlterDefaultPrivileges,
    CreateIndex,
    CreatePolicy,
    CreateRole,
    DisableRls,
    DropColumn,
    DropColumnDefault,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropPolicy,
    DropTable,
    EnableRls,
    ForceRls,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    RenameColumn,
    RenameConstraint,
    RenameIndex,
    RenameTable,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
    SetColumnDefault,
    SetComment,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
)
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
_SCHEMA_ALL_PRIVS: frozenset[Privilege] = frozenset({Privilege.USAGE, Privilege.CREATE})

type GrantKey = tuple[str, GrantTargetKind, str, str | None]
type ColumnOp = (
    AddColumn
    | DropColumn
    | RenameColumn
    | AlterColumnType
    | AlterColumnExpression
    | SetColumnDefault
    | DropColumnDefault
    | SetNotNull
    | DropNotNull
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


class _Named(Protocol):
    @property
    def name(self) -> str: ...


def _upsert_named[T: _Named](items: tuple[T, ...], new_item: T) -> tuple[T, ...]:
    new_name = new_item.name
    kept = [it for it in items if it.name != new_name]
    kept.append(new_item)
    return tuple(sorted(kept, key=lambda it: it.name))


class ReplayState:
    """Mutable intermediate catalog state built while replaying a `Migration` sequence."""

    __slots__ = ("default_schema", "extensions", "grants", "roles", "schemas", "tables")

    def __init__(self, default_schema: str, schemas: Sequence[str]) -> None:
        self.default_schema = default_schema
        self.schemas: set[str] = set(schemas)
        self.tables: dict[tuple[str, str], TableSnapshot] = {}
        self.extensions: set[str] = set()
        self.roles: set[str] = set()
        self.grants: dict[GrantKey, set[Privilege]] = defaultdict(set)

    def require_table(self, eff: str, bare: str, *, op_kind: str) -> TableSnapshot:
        tbl = self.tables.get((eff, bare))
        if tbl is None:
            raise MigrationError(
                f"Cannot replay {op_kind} on unknown table {eff}.{bare!r}; "
                "ensure earlier migrations create the table first."
            )
        return tbl

    def update_col(
        self,
        eff: str,
        bare: str,
        col_name: str,
        *,
        op_kind: str,
        updates: Mapping[str, object],
    ) -> None:
        tbl = self.require_table(eff, bare, op_kind=op_kind)
        found = False
        new_cols: list[ColumnSnapshot] = []
        for col in tbl.columns:
            if col.name == col_name:
                found = True
                new_cols.append(replace(col, **updates))
            else:
                new_cols.append(col)
        if not found:
            raise MigrationError(
                f"Cannot replay {op_kind} on unknown column {eff}.{bare}.{col_name!r}."
            )
        self.tables[(eff, bare)] = replace(tbl, columns=tuple(new_cols))


def _expand_privs(privs: Sequence[Privilege], *, target_kind: GrantTargetKind) -> set[Privilege]:
    out: set[Privilege] = set()
    for p in privs:
        if p is Privilege.ALL:
            if target_kind in (GrantTargetKind.TABLE, GrantTargetKind.DEFAULT_TABLES):
                out.update(_TABLE_ALL_PRIVS)
            elif target_kind in (GrantTargetKind.SEQUENCES, GrantTargetKind.DEFAULT_SEQUENCES):
                out.update(_SEQ_ALL_PRIVS)
            else:
                out.update(_SCHEMA_ALL_PRIVS)
        else:
            out.add(p)
    return out


def drop_schema_state(state: ReplayState, schema_name: str) -> None:
    state.schemas.discard(schema_name)
    for key in [k for k in state.tables if k[0] == schema_name]:
        del state.tables[key]
    for gkey in [k for k in state.grants if k[2] == schema_name]:
        del state.grants[gkey]


def drop_table_state(state: ReplayState, op: DropTable) -> None:
    eff, bare = split_table(op._table_str(), state.default_schema, op.schema)
    state.tables.pop((eff, bare), None)
    for gkey in [
        k for k in state.grants if k[1] is GrantTargetKind.TABLE and k[2] == eff and k[3] == bare
    ]:
        del state.grants[gkey]


def rename_table_state(state: ReplayState, op: RenameTable) -> None:
    eff, old_bare = split_table(op.old_name, state.default_schema, op.schema)
    _, new_bare = split_table(op.new_name, eff)
    tbl = state.require_table(eff, old_bare, op_kind=op.op_kind)
    del state.tables[(eff, old_bare)]
    state.tables[(eff, new_bare)] = replace(tbl, name=new_bare, schema=eff)
    for (src_sch, src_name), other in list(state.tables.items()):
        updated_fks = tuple(
            replace(fk, ref_table=new_bare)
            if (fk.ref_schema or src_sch) == eff and fk.ref_table == old_bare
            else fk
            for fk in other.foreign_keys
        )
        if updated_fks != other.foreign_keys:
            state.tables[(src_sch, src_name)] = replace(other, foreign_keys=updated_fks)
    for gkey in [
        k
        for k in state.grants
        if k[1] is GrantTargetKind.TABLE and k[2] == eff and k[3] == old_bare
    ]:
        privs = state.grants.pop(gkey)
        state.grants[(gkey[0], gkey[1], gkey[2], new_bare)].update(privs)


def _add_column(state: ReplayState, op: AddColumn) -> None:
    eff, bare = split_table(op._table_str(), state.default_schema)
    tbl = state.require_table(eff, bare, op_kind=op.op_kind)
    cols = (*(c for c in tbl.columns if c.name != op.column.name), op.column)
    pk_cols = tbl.primary_key_columns
    if op.column.primary_key and op.column.name not in pk_cols:
        pk_cols = (*pk_cols, op.column.name)
    state.tables[(eff, bare)] = replace(tbl, columns=cols, primary_key_columns=pk_cols)


def _drop_column(state: ReplayState, op: DropColumn) -> None:
    eff, bare = split_table(op._table_str(), state.default_schema)
    col_name = op._col_str()
    tbl = state.require_table(eff, bare, op_kind=op.op_kind)
    state.tables[(eff, bare)] = replace(
        tbl,
        columns=tuple(c for c in tbl.columns if c.name != col_name),
        primary_key_columns=tuple(c for c in tbl.primary_key_columns if c != col_name),
        unique_constraints=tuple(u for u in tbl.unique_constraints if col_name not in u.columns),
        foreign_keys=tuple(fk for fk in tbl.foreign_keys if col_name not in fk.columns),
        indexes=tuple(ix for ix in tbl.indexes if col_name not in ix.columns),
    )


def _rename_column(state: ReplayState, op: RenameColumn) -> None:
    eff, bare = split_table(op._table_str(), state.default_schema, op.schema)
    old_c, new_c = op.old_name, op.new_name
    tbl = state.require_table(eff, bare, op_kind=op.op_kind)

    def ren(name: str) -> str:
        return new_c if name == old_c else name

    part = (
        replace(tbl.partition_by, columns=tuple(ren(c) for c in tbl.partition_by.columns))
        if tbl.partition_by is not None
        else None
    )
    state.tables[(eff, bare)] = replace(
        tbl,
        columns=tuple(replace(c, name=ren(c.name)) for c in tbl.columns),
        primary_key_columns=tuple(ren(c) for c in tbl.primary_key_columns),
        unique_constraints=tuple(
            replace(u, columns=tuple(ren(c) for c in u.columns)) for u in tbl.unique_constraints
        ),
        foreign_keys=tuple(
            replace(fk, columns=tuple(ren(c) for c in fk.columns)) for fk in tbl.foreign_keys
        ),
        indexes=tuple(
            replace(
                ix,
                columns=tuple(ren(c) for c in ix.columns),
                include=tuple(ren(c) for c in ix.include),
            )
            for ix in tbl.indexes
        ),
        temporal_constraints=tuple(
            replace(
                tc, columns=tuple(ren(c) for c in tc.columns), range_column=ren(tc.range_column)
            )
            for tc in tbl.temporal_constraints
        ),
        excludes=tuple(
            replace(ex, elements=tuple((ren(c), oper) for c, oper in ex.elements))
            for ex in tbl.excludes
        ),
        partition_by=part,
    )
    for (src_sch, src_name), other in list(state.tables.items()):
        updated_fks = tuple(
            replace(fk, ref_columns=tuple(ren(c) for c in fk.ref_columns))
            if (fk.ref_schema or src_sch) == eff and fk.ref_table == bare
            else fk
            for fk in other.foreign_keys
        )
        if updated_fks != other.foreign_keys:
            state.tables[(src_sch, src_name)] = replace(other, foreign_keys=updated_fks)


def apply_column_op(state: ReplayState, op: ColumnOp) -> None:
    if isinstance(op, AddColumn):
        _add_column(state, op)
        return
    if isinstance(op, DropColumn):
        _drop_column(state, op)
        return
    if isinstance(op, RenameColumn):
        _rename_column(state, op)
        return
    eff, bare = split_table(op._table_str(), state.default_schema)
    match op:
        case AlterColumnType():
            updates: dict[str, object] = {"pg_type": normalize_pg_type(op.new_type)}
        case AlterColumnExpression():
            updates = {"generated_expr": op.new_expr, "generated_stored": op.stored}
        case SetColumnDefault():
            updates = {"default_sql": op.default_sql}
        case DropColumnDefault():
            updates = {"default_sql": None}
        case SetNotNull():
            updates = {"nullable": False, "not_null_validated": True}
        case DropNotNull():
            updates = {"nullable": True, "not_null_constraint": None, "not_null_validated": True}
    state.update_col(eff, bare, op._col_str(), op_kind=op.op_kind, updates=updates)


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
            updated = replace(tbl, foreign_keys=_upsert_named(tbl.foreign_keys, op.fk))
        case AddCheck():
            updated = replace(tbl, checks=_upsert_named(tbl.checks, op.check))
        case AddUnique():
            updated = replace(
                tbl, unique_constraints=_upsert_named(tbl.unique_constraints, op.unique)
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
                tbl, temporal_constraints=_upsert_named(tbl.temporal_constraints, op.temporal)
            )
        case AddExclude():
            updated = replace(tbl, excludes=_upsert_named(tbl.excludes, op.exclude))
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
    return updated


def apply_constraint_op(state: ReplayState, op: ConstraintOp) -> None:
    eff, bare = split_table(op._table_str(), state.default_schema, getattr(op, "schema", None))
    tbl = state.require_table(eff, bare, op_kind=op.op_kind)
    state.tables[(eff, bare)] = _mutate_constraint(tbl, op)


def _mutate_index_or_meta(tbl: TableSnapshot, op: IndexMetaOp) -> TableSnapshot:
    match op:
        case CreateIndex():
            updated = replace(tbl, indexes=_upsert_named(tbl.indexes, op.index))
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
            updated = replace(tbl, policies=_upsert_named(tbl.policies, op.policy))
        case DropPolicy():
            updated = replace(tbl, policies=tuple(p for p in tbl.policies if p.name != op.name))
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
