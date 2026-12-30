"""Table-level snapshot mutation helpers for offline migration replay."""

from collections.abc import Callable
from dataclasses import replace

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    MigrationError,
    TableSnapshot,
    sort_type_seeds,
)
from pgdorm.migrate._plan._op_base import PlanOp, extract_referenced_cols
from pgdorm.migrate._plan._ops_col_alter import (
    AlterColumnExpression,
    AlterColumnType,
    DropColumnDefault,
    DropIdentity,
    DropNotNull,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate._plan._ops_columns import AddColumn, DropColumn
from pgdorm.migrate._plan._ops_con_check import AddCheck, AddExclude, AddTemporalConstraint
from pgdorm.migrate._plan._ops_constraints import AddForeignKey, AddPrimaryKey, AddUnique
from pgdorm.migrate._plan._ops_constraints_misc import (
    AlterConstraintDeferrable,
    AlterConstraintEnforced,
    DropConstraint,
    RenameConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_data import SyncTypeTable
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex, RenameIndex
from pgdorm.migrate._plan._ops_maint import SetComment
from pgdorm.migrate._plan._ops_policy import (
    CreatePolicy,
    DisableRls,
    DropPolicy,
    EnableRls,
    ForceRls,
)
from pgdorm.migrate._plan._ops_table import AlterTableStorageParams
from pgdorm.migrate._plan._ops_triggers import SetAppendOnly


def _drop_column_cascade(tbl: TableSnapshot, col_name: str) -> TableSnapshot:
    known = {c.name for c in tbl.columns}
    checks = tuple(
        ck for ck in tbl.checks if col_name not in extract_referenced_cols(ck.expr_sql, known)
    )
    temporals = tuple(
        tc
        for tc in tbl.temporal_constraints
        if col_name not in tc.columns and tc.range_column != col_name
    )
    excludes = tuple(
        ex
        for ex in tbl.excludes
        if all(c != col_name for c, _ in ex.elements)
        and col_name not in extract_referenced_cols(ex.where_sql, known)
    )
    uniques = tuple(uq for uq in tbl.unique_constraints if col_name not in uq.columns)
    fks = tuple(fk for fk in tbl.foreign_keys if col_name not in fk.columns)
    indexes = tuple(
        ix
        for ix in tbl.indexes
        if col_name not in ix.columns
        and col_name not in ix.include
        and col_name not in extract_referenced_cols(ix.where_sql, known)
        and not any(ex and col_name in extract_referenced_cols(ex, known) for ex in ix.exprs)
    )
    return replace(
        tbl,
        columns=tuple(c for c in tbl.columns if c.name != col_name),
        primary_key_columns=tuple(c for c in tbl.primary_key_columns if c != col_name),
        checks=checks,
        temporal_constraints=temporals,
        excludes=excludes,
        unique_constraints=uniques,
        foreign_keys=fks,
        indexes=indexes,
    )


def _rename_column_in_tbl(tbl: TableSnapshot, old_name: str, new_name: str) -> TableSnapshot:
    def _sw(cols: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(new_name if c == old_name else c for c in cols)

    cols = tuple(replace(c, name=new_name) if c.name == old_name else c for c in tbl.columns)
    fks = tuple(
        replace(
            fk,
            columns=_sw(fk.columns),
            ref_columns=_sw(fk.ref_columns)
            if fk.ref_table == tbl.name and (not fk.ref_schema or fk.ref_schema == tbl.schema)
            else fk.ref_columns,
        )
        for fk in tbl.foreign_keys
    )
    uqs = tuple(replace(u, columns=_sw(u.columns)) for u in tbl.unique_constraints)
    temps = tuple(
        replace(
            t,
            columns=_sw(t.columns),
            range_column=new_name if t.range_column == old_name else t.range_column,
        )
        for t in tbl.temporal_constraints
    )
    exs = tuple(
        replace(e, elements=tuple((new_name if c == old_name else c, op) for c, op in e.elements))
        for e in tbl.excludes
    )
    idxs = tuple(
        replace(ix, columns=_sw(ix.columns), include=_sw(ix.include)) for ix in tbl.indexes
    )
    part = (
        replace(tbl.partition_by, columns=_sw(tbl.partition_by.columns))
        if tbl.partition_by is not None
        else None
    )
    return replace(
        tbl,
        columns=cols,
        primary_key_columns=_sw(tbl.primary_key_columns),
        foreign_keys=fks,
        unique_constraints=uqs,
        temporal_constraints=temps,
        excludes=exs,
        indexes=idxs,
        partition_by=part,
    )


def _rename_constraint_in_tbl(tbl: TableSnapshot, old_name: str, new_name: str) -> TableSnapshot:
    cols = tuple(
        replace(c, not_null_constraint=new_name) if c.not_null_constraint == old_name else c
        for c in tbl.columns
    )
    return replace(
        tbl,
        columns=cols,
        primary_key_name=new_name if tbl.primary_key_name == old_name else tbl.primary_key_name,
        foreign_keys=tuple(
            replace(f, name=new_name) if f.name == old_name else f for f in tbl.foreign_keys
        ),
        unique_constraints=tuple(
            replace(u, name=new_name) if u.name == old_name else u for u in tbl.unique_constraints
        ),
        checks=tuple(replace(c, name=new_name) if c.name == old_name else c for c in tbl.checks),
        temporal_constraints=tuple(
            replace(t, name=new_name) if t.name == old_name else t for t in tbl.temporal_constraints
        ),
        excludes=tuple(
            replace(e, name=new_name) if e.name == old_name else e for e in tbl.excludes
        ),
    )


def _replace_col(
    tbl: TableSnapshot,
    col_name: str,
    op_kind: str,
    fn: Callable[[ColumnSnapshot], ColumnSnapshot],
) -> TableSnapshot:
    if not any(c.name == col_name for c in tbl.columns):
        raise MigrationError(
            f"Cannot replay {op_kind}: unknown column '{col_name}' on table '{tbl.name}'"
        )
    return replace(
        tbl,
        columns=tuple(fn(c) if c.name == col_name else c for c in tbl.columns),
    )


def _mut_add_column(tbl: TableSnapshot, op: AddColumn) -> TableSnapshot:
    return replace(tbl, columns=(*tbl.columns, op.column))


def _mut_drop_column(tbl: TableSnapshot, op: DropColumn) -> TableSnapshot:
    return _drop_column_cascade(tbl, op.column)


def _mut_alter_col_type(tbl: TableSnapshot, op: AlterColumnType) -> TableSnapshot:
    return _replace_col(tbl, op.column, op.op_kind, lambda c: replace(c, pg_type=op.new_type))


def _mut_alter_col_expr(tbl: TableSnapshot, op: AlterColumnExpression) -> TableSnapshot:
    return _replace_col(
        tbl,
        op.column,
        op.op_kind,
        lambda c: replace(c, generated_expr=op.new_expr, generated_stored=op.stored),
    )


def _mut_set_col_default(tbl: TableSnapshot, op: SetColumnDefault) -> TableSnapshot:
    return _replace_col(
        tbl, op.column, op.op_kind, lambda c: replace(c, default_sql=op.default_sql)
    )


def _mut_drop_col_default(tbl: TableSnapshot, op: DropColumnDefault) -> TableSnapshot:
    return _replace_col(tbl, op.column, op.op_kind, lambda c: replace(c, default_sql=None))


def _mut_set_not_null(tbl: TableSnapshot, op: SetNotNull) -> TableSnapshot:
    return _replace_col(
        tbl,
        op.column,
        op.op_kind,
        lambda c: replace(
            c,
            nullable=False,
            not_null_constraint=op.constraint_name or c.not_null_constraint,
            not_null_validated=True,
        ),
    )


def _mut_drop_not_null(tbl: TableSnapshot, op: DropNotNull) -> TableSnapshot:
    return _replace_col(
        tbl,
        op.column,
        op.op_kind,
        lambda c: replace(c, nullable=True, not_null_constraint=None),
    )


def _mut_drop_identity(tbl: TableSnapshot, op: DropIdentity) -> TableSnapshot:
    return _replace_col(
        tbl,
        op.column,
        op.op_kind,
        lambda c: replace(c, identity=False),
    )


def _mut_add_pk(tbl: TableSnapshot, op: AddPrimaryKey) -> TableSnapshot:
    pk_set = set(op.columns)
    cols = tuple(replace(c, primary_key=c.name in pk_set) for c in tbl.columns)
    indexes = (
        tuple(ix for ix in tbl.indexes if ix.name != op.using_index)
        if op.using_index
        else tbl.indexes
    )
    return replace(
        tbl,
        columns=cols,
        primary_key_columns=op.columns,
        primary_key_name=op.name,
        indexes=indexes,
    )


def _mut_add_fk(tbl: TableSnapshot, op: AddForeignKey) -> TableSnapshot:
    return replace(tbl, foreign_keys=(*tbl.foreign_keys, replace(op.fk, validated=True)))


def _mut_add_unique(tbl: TableSnapshot, op: AddUnique) -> TableSnapshot:
    return replace(tbl, unique_constraints=(*tbl.unique_constraints, op.unique))


def _mut_add_check(tbl: TableSnapshot, op: AddCheck) -> TableSnapshot:
    return replace(tbl, checks=(*tbl.checks, replace(op.check, validated=True)))


def _mut_add_exclude(tbl: TableSnapshot, op: AddExclude) -> TableSnapshot:
    return replace(tbl, excludes=(*tbl.excludes, op.exclude))


def _mut_add_temporal(tbl: TableSnapshot, op: AddTemporalConstraint) -> TableSnapshot:
    return replace(tbl, temporal_constraints=(*tbl.temporal_constraints, op.temporal))


def _mut_drop_constraint(tbl: TableSnapshot, op: DropConstraint) -> TableSnapshot:
    dropping_pk = tbl.primary_key_name == op.name or op.constraint_kind.value == "pk"
    cols = tuple(replace(c, primary_key=False) for c in tbl.columns) if dropping_pk else tbl.columns
    return replace(
        tbl,
        columns=cols,
        primary_key_columns=() if dropping_pk else tbl.primary_key_columns,
        primary_key_name=None if dropping_pk else tbl.primary_key_name,
        foreign_keys=tuple(x for x in tbl.foreign_keys if x.name != op.name),
        unique_constraints=tuple(x for x in tbl.unique_constraints if x.name != op.name),
        checks=tuple(x for x in tbl.checks if x.name != op.name),
        temporal_constraints=tuple(x for x in tbl.temporal_constraints if x.name != op.name),
        excludes=tuple(x for x in tbl.excludes if x.name != op.name),
    )


def _mut_validate_constraint(tbl: TableSnapshot, op: ValidateConstraint) -> TableSnapshot:
    return replace(
        tbl,
        columns=tuple(
            replace(c, not_null_validated=True) if c.not_null_constraint == op.name else c
            for c in tbl.columns
        ),
        foreign_keys=tuple(
            replace(f, validated=True) if f.name == op.name else f for f in tbl.foreign_keys
        ),
        checks=tuple(replace(c, validated=True) if c.name == op.name else c for c in tbl.checks),
    )


def _mut_alter_constraint_deferrable(
    tbl: TableSnapshot, op: AlterConstraintDeferrable
) -> TableSnapshot:
    return replace(
        tbl,
        foreign_keys=tuple(
            replace(
                f,
                deferrable=op.deferrable,
                initially_deferred=op.initially_deferred,
            )
            if f.name == op.name
            else f
            for f in tbl.foreign_keys
        ),
    )


def _mut_alter_constraint_enforced(
    tbl: TableSnapshot, op: AlterConstraintEnforced
) -> TableSnapshot:
    return replace(
        tbl,
        foreign_keys=tuple(
            replace(f, enforced=op.enforced, validated=op.enforced) if f.name == op.name else f
            for f in tbl.foreign_keys
        ),
        checks=tuple(
            replace(c, enforced=op.enforced, validated=op.enforced) if c.name == op.name else c
            for c in tbl.checks
        ),
    )


def _mut_rename_constraint(tbl: TableSnapshot, op: RenameConstraint) -> TableSnapshot:
    return _rename_constraint_in_tbl(tbl, op.old_name, op.new_name)


def _mut_create_index(tbl: TableSnapshot, op: CreateIndex) -> TableSnapshot:
    return replace(tbl, indexes=(*tbl.indexes, replace(op.index, valid=True)))


def _mut_drop_index(tbl: TableSnapshot, op: DropIndex) -> TableSnapshot:
    return replace(tbl, indexes=tuple(i for i in tbl.indexes if i.name != op.name))


def _mut_rename_index(tbl: TableSnapshot, op: RenameIndex) -> TableSnapshot:
    return replace(
        tbl,
        indexes=tuple(
            replace(i, name=op.new_name) if i.name == op.old_name else i for i in tbl.indexes
        ),
    )


def _mut_enable_rls(tbl: TableSnapshot, op: EnableRls) -> TableSnapshot:
    return replace(tbl, rls_enabled=True, rls_forced=tbl.rls_forced or op.force)


def _mut_force_rls(tbl: TableSnapshot, op: ForceRls) -> TableSnapshot:
    return replace(tbl, rls_forced=op.force)


def _mut_disable_rls(tbl: TableSnapshot, op: DisableRls) -> TableSnapshot:
    return replace(tbl, rls_enabled=False, rls_forced=False if op.no_force else tbl.rls_forced)


def _mut_create_policy(tbl: TableSnapshot, op: CreatePolicy) -> TableSnapshot:
    existing = tuple(p for p in tbl.policies if p.name != op.policy.name)
    return replace(tbl, policies=tuple(sorted((*existing, op.policy), key=lambda p: p.name)))


def _mut_drop_policy(tbl: TableSnapshot, op: DropPolicy) -> TableSnapshot:
    return replace(tbl, policies=tuple(p for p in tbl.policies if p.name != op.name))


def _mut_set_comment(tbl: TableSnapshot, op: SetComment) -> TableSnapshot:
    if op.column is None:
        return replace(tbl, comment=op.comment)
    cols = tuple(replace(c, comment=op.comment) if c.name == op.column else c for c in tbl.columns)
    return replace(tbl, columns=cols)


def _mut_sync_type_table(tbl: TableSnapshot, op: SyncTypeTable) -> TableSnapshot:
    merged = dict(tbl.type_seeds) if not op.prune else {}
    merged.update(op.seeds)
    return replace(tbl, type_seeds=sort_type_seeds(merged.items()))


def _mut_alter_table_storage_params(
    tbl: TableSnapshot, op: AlterTableStorageParams
) -> TableSnapshot:
    params = dict(tbl.storage_params)
    for k in op.reset_params:
        params.pop(k, None)
    params.update(op.set_params)
    return replace(tbl, storage_params=tuple(sorted(params.items())))


def _mut_set_append_only(tbl: TableSnapshot, op: SetAppendOnly) -> TableSnapshot:
    return replace(tbl, append_only=op.enabled)


_TABLE_MUTATORS: dict[type[PlanOp], Callable[..., TableSnapshot]] = {
    AddColumn: _mut_add_column,
    DropColumn: _mut_drop_column,
    AlterColumnType: _mut_alter_col_type,
    AlterColumnExpression: _mut_alter_col_expr,
    AlterTableStorageParams: _mut_alter_table_storage_params,
    SetColumnDefault: _mut_set_col_default,
    DropColumnDefault: _mut_drop_col_default,
    SetNotNull: _mut_set_not_null,
    DropNotNull: _mut_drop_not_null,
    DropIdentity: _mut_drop_identity,
    AddPrimaryKey: _mut_add_pk,
    AddForeignKey: _mut_add_fk,
    AddUnique: _mut_add_unique,
    AddCheck: _mut_add_check,
    AddExclude: _mut_add_exclude,
    AddTemporalConstraint: _mut_add_temporal,
    DropConstraint: _mut_drop_constraint,
    ValidateConstraint: _mut_validate_constraint,
    AlterConstraintDeferrable: _mut_alter_constraint_deferrable,
    AlterConstraintEnforced: _mut_alter_constraint_enforced,
    RenameConstraint: _mut_rename_constraint,
    CreateIndex: _mut_create_index,
    DropIndex: _mut_drop_index,
    RenameIndex: _mut_rename_index,
    EnableRls: _mut_enable_rls,
    ForceRls: _mut_force_rls,
    DisableRls: _mut_disable_rls,
    CreatePolicy: _mut_create_policy,
    DropPolicy: _mut_drop_policy,
    SetComment: _mut_set_comment,
    SetAppendOnly: _mut_set_append_only,
    SyncTypeTable: _mut_sync_type_table,
}


def _mutate_table(tbl: TableSnapshot, op: PlanOp) -> TableSnapshot:
    mutator = _TABLE_MUTATORS.get(type(op))
    return mutator(tbl, op) if mutator is not None else tbl
