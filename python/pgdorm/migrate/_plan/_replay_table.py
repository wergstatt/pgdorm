"""Table-level snapshot mutation helpers for offline migration replay."""

from collections.abc import Callable
from dataclasses import replace

from pgdorm.migrate._catalog import ColumnSnapshot, MigrationError, TableSnapshot
from pgdorm.migrate._plan._op_base import PlanOp, extract_referenced_cols
from pgdorm.migrate._plan._ops_col_alter import (
    AlterColumnExpression,
    AlterColumnType,
    DropColumnDefault,
    DropNotNull,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate._plan._ops_columns import AddColumn, DropColumn, RenameColumn
from pgdorm.migrate._plan._ops_con_check import AddCheck, AddExclude, AddTemporalConstraint
from pgdorm.migrate._plan._ops_constraints import AddForeignKey, AddPrimaryKey, AddUnique
from pgdorm.migrate._plan._ops_constraints_misc import (
    AlterConstraintEnforced,
    DropConstraint,
    RenameConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_data import SyncTypeTable
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex, RenameIndex
from pgdorm.migrate._plan._ops_maint import SetComment
from pgdorm.migrate._plan._ops_policy import CreatePolicy, DropPolicy
from pgdorm.migrate._plan._ops_rls import DisableRls, EnableRls, ForceRls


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


def _mutate_col_alter(tbl: TableSnapshot, op: PlanOp) -> TableSnapshot | None:
    res: TableSnapshot | None = None
    if isinstance(op, AlterColumnType):
        res = _replace_col(tbl, op.column, op.op_kind, lambda c: replace(c, pg_type=op.new_type))
    elif isinstance(op, AlterColumnExpression):
        res = _replace_col(
            tbl,
            op.column,
            op.op_kind,
            lambda c: replace(c, generated_expr=op.new_expr, generated_stored=op.stored),
        )
    elif isinstance(op, SetColumnDefault):
        res = _replace_col(
            tbl, op.column, op.op_kind, lambda c: replace(c, default_sql=op.default_sql)
        )
    elif isinstance(op, DropColumnDefault):
        res = _replace_col(tbl, op.column, op.op_kind, lambda c: replace(c, default_sql=None))
    elif isinstance(op, SetNotNull):
        res = _replace_col(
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
    elif isinstance(op, DropNotNull):
        res = _replace_col(
            tbl,
            op.column,
            op.op_kind,
            lambda c: replace(c, nullable=True, not_null_constraint=None),
        )
    return res


def _mutate_add_constraint(tbl: TableSnapshot, op: PlanOp) -> TableSnapshot | None:
    res: TableSnapshot | None = None
    if isinstance(op, AddPrimaryKey):
        pk_set = set(op.columns)
        cols = tuple(replace(c, primary_key=c.name in pk_set) for c in tbl.columns)
        res = replace(tbl, columns=cols, primary_key_columns=op.columns, primary_key_name=op.name)
    elif isinstance(op, AddForeignKey):
        res = replace(tbl, foreign_keys=(*tbl.foreign_keys, replace(op.fk, validated=True)))
    elif isinstance(op, AddUnique):
        res = replace(tbl, unique_constraints=(*tbl.unique_constraints, op.unique))
    elif isinstance(op, AddCheck):
        res = replace(tbl, checks=(*tbl.checks, replace(op.check, validated=True)))
    elif isinstance(op, AddExclude):
        res = replace(tbl, excludes=(*tbl.excludes, op.exclude))
    elif isinstance(op, AddTemporalConstraint):
        res = replace(tbl, temporal_constraints=(*tbl.temporal_constraints, op.temporal))
    return res


def _mutate_drop_constraint(tbl: TableSnapshot, op: DropConstraint) -> TableSnapshot:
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


def _mutate_table_constraints(tbl: TableSnapshot, op: PlanOp) -> TableSnapshot | None:
    added = _mutate_add_constraint(tbl, op)
    if added is not None:
        return added
    if isinstance(op, DropConstraint):
        return _mutate_drop_constraint(tbl, op)
    if isinstance(op, ValidateConstraint):
        return replace(
            tbl,
            columns=tuple(
                replace(c, not_null_validated=True) if c.not_null_constraint == op.name else c
                for c in tbl.columns
            ),
            foreign_keys=tuple(
                replace(f, validated=True) if f.name == op.name else f for f in tbl.foreign_keys
            ),
            checks=tuple(
                replace(c, validated=True) if c.name == op.name else c for c in tbl.checks
            ),
        )
    if isinstance(op, AlterConstraintEnforced):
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
    if isinstance(op, RenameConstraint):
        return _rename_constraint_in_tbl(tbl, op.old_name, op.new_name)
    return None


def _mutate_index_or_rls(tbl: TableSnapshot, op: PlanOp) -> TableSnapshot | None:
    res: TableSnapshot | None = None
    if isinstance(op, CreateIndex):
        res = replace(tbl, indexes=(*tbl.indexes, replace(op.index, valid=True)))
    elif isinstance(op, DropIndex):
        res = replace(tbl, indexes=tuple(i for i in tbl.indexes if i.name != op.name))
    elif isinstance(op, RenameIndex):
        res = replace(
            tbl,
            indexes=tuple(
                replace(i, name=op.new_name) if i.name == op.old_name else i for i in tbl.indexes
            ),
        )
    elif isinstance(op, EnableRls):
        res = replace(tbl, rls_enabled=True, rls_forced=tbl.rls_forced or op.force)
    elif isinstance(op, ForceRls):
        res = replace(tbl, rls_forced=op.force)
    elif isinstance(op, DisableRls):
        res = replace(tbl, rls_enabled=False, rls_forced=False if op.no_force else tbl.rls_forced)
    return res


def _mutate_table_misc(tbl: TableSnapshot, op: PlanOp) -> TableSnapshot:
    res = _mutate_index_or_rls(tbl, op)
    if res is not None:
        return res
    out = tbl
    if isinstance(op, CreatePolicy):
        existing = tuple(p for p in tbl.policies if p.name != op.policy.name)
        out = replace(tbl, policies=tuple(sorted((*existing, op.policy), key=lambda p: p.name)))
    elif isinstance(op, DropPolicy):
        out = replace(tbl, policies=tuple(p for p in tbl.policies if p.name != op.name))
    elif isinstance(op, SetComment):
        if op.column is None:
            out = replace(tbl, comment=op.comment)
        else:
            cols = tuple(
                replace(c, comment=op.comment) if c.name == op.column else c for c in tbl.columns
            )
            out = replace(tbl, columns=cols)
    elif isinstance(op, SyncTypeTable):
        merged = dict(tbl.type_seeds) if not op.prune else {}
        merged.update(op.seeds)
        out = replace(tbl, type_seeds=tuple(sorted(merged.items())))
    return out


def _mutate_table(tbl: TableSnapshot, op: PlanOp) -> TableSnapshot:
    if isinstance(op, AddColumn):
        return replace(tbl, columns=(*tbl.columns, op.column))
    if isinstance(op, DropColumn):
        return _drop_column_cascade(tbl, op.column)
    if isinstance(op, RenameColumn):
        cols = tuple(
            replace(c, name=op.new_name) if c.name == op.old_name else c for c in tbl.columns
        )
        return replace(tbl, columns=cols)
    altered = _mutate_col_alter(tbl, op)
    if altered is not None:
        return altered
    constrained = _mutate_table_constraints(tbl, op)
    if constrained is not None:
        return constrained
    return _mutate_table_misc(tbl, op)
