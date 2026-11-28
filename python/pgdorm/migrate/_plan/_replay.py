from collections.abc import Sequence
from dataclasses import replace
from typing import assert_never

from pgdorm.migrate._catalog import (
    MigrationError,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    normalize_pg_type,
    normalize_sql_expr,
)
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddColumn,
    AddColumnIdentity,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterColumnExpression,
    AlterColumnType,
    AnalyzeTable,
    CreateIndex,
    CreatePolicy,
    CreateSchema,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropColumnIdentity,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropSchema,
    DropTable,
    EnableRls,
    GrantSchema,
    MigrationOp,
    RenameColumn,
    RenameTable,
    RestartIdentity,
    RunPython,
    SetColumnDefault,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
)


def _require_table(snap: SchemaSnapshot, table: str, op_kind: str) -> TableSnapshot:
    tbl = snap.tables.get(table)
    if tbl is None:
        raise MigrationError(f"Cannot apply {op_kind}: table {table!r} does not exist")
    return tbl


def _with_table(snap: SchemaSnapshot, tbl: TableSnapshot) -> SchemaSnapshot:
    tables = dict(snap.tables)
    tables[tbl.name] = tbl
    return SchemaSnapshot(schema=snap.schema, tables=tables)


def _rename_in_tuple(items: tuple[str, ...], old: str, new: str) -> tuple[str, ...]:
    return tuple(new if x == old else x for x in items)


def _apply_rename_table(snap: SchemaSnapshot, old_name: str, new_name: str) -> SchemaSnapshot:
    tbl = _require_table(snap, old_name, "rename_table")
    if new_name in snap.tables:
        raise MigrationError(f"Cannot apply rename_table: target {new_name!r} already exists")
    tables: dict[str, TableSnapshot] = {}
    for tname, cur in snap.tables.items():
        new_fks = tuple(
            replace(fk, ref_table=new_name)
            if (fk.ref_schema or snap.schema) == snap.schema and fk.ref_table == old_name
            else fk
            for fk in cur.foreign_keys
        )
        if tname == old_name:
            tables[new_name] = replace(tbl, name=new_name, foreign_keys=new_fks)
        else:
            tables[tname] = replace(cur, foreign_keys=new_fks)
    return SchemaSnapshot(schema=snap.schema, tables=tables)


def _apply_rename_column(
    snap: SchemaSnapshot, table: str, old_name: str, new_name: str
) -> SchemaSnapshot:
    tbl = _require_table(snap, table, "rename_column")
    col_map = tbl.column_map()
    if old_name not in col_map:
        raise MigrationError(f"Cannot apply rename_column: {table}.{old_name} does not exist")
    if new_name in col_map:
        raise MigrationError(f"Cannot apply rename_column: {table}.{new_name} already exists")

    new_cols = tuple(replace(c, name=new_name) if c.name == old_name else c for c in tbl.columns)
    new_uqs = tuple(
        replace(u, columns=_rename_in_tuple(u.columns, old_name, new_name))
        for u in tbl.unique_constraints
    )
    new_tcs = tuple(
        replace(
            tc,
            columns=_rename_in_tuple(tc.columns, old_name, new_name),
            range_column=new_name if tc.range_column == old_name else tc.range_column,
        )
        for tc in tbl.temporal_constraints
    )
    new_idxs = tuple(
        replace(idx, columns=_rename_in_tuple(idx.columns, old_name, new_name))
        for idx in tbl.indexes
    )
    new_part = (
        replace(
            tbl.partition_by,
            columns=_rename_in_tuple(tbl.partition_by.columns, old_name, new_name),
        )
        if tbl.partition_by is not None
        else None
    )

    tables: dict[str, TableSnapshot] = {}
    for tname, cur in snap.tables.items():
        base = (
            replace(
                tbl,
                columns=new_cols,
                primary_key_columns=_rename_in_tuple(tbl.primary_key_columns, old_name, new_name),
                unique_constraints=new_uqs,
                temporal_constraints=new_tcs,
                indexes=new_idxs,
                partition_by=new_part,
            )
            if tname == table
            else cur
        )
        updated_fks = tuple(
            replace(
                fk,
                columns=(
                    _rename_in_tuple(fk.columns, old_name, new_name)
                    if tname == table
                    else fk.columns
                ),
                ref_columns=(
                    _rename_in_tuple(fk.ref_columns, old_name, new_name)
                    if (fk.ref_schema or snap.schema) == snap.schema and fk.ref_table == table
                    else fk.ref_columns
                ),
            )
            for fk in base.foreign_keys
        )
        tables[tname] = replace(base, foreign_keys=updated_fks)
    return SchemaSnapshot(schema=snap.schema, tables=tables)


def _apply_drop_constraint(snap: SchemaSnapshot, table: str, name: str) -> SchemaSnapshot:
    tbl = _require_table(snap, table, "drop_constraint")
    fks = tuple(f for f in tbl.foreign_keys if f.name != name)
    uqs = tuple(u for u in tbl.unique_constraints if u.name != name)
    chks = tuple(c for c in tbl.checks if c.name != name)
    tcs = tuple(t for t in tbl.temporal_constraints if t.name != name)
    matched = (
        len(fks) < len(tbl.foreign_keys)
        or len(uqs) < len(tbl.unique_constraints)
        or len(chks) < len(tbl.checks)
        or len(tcs) < len(tbl.temporal_constraints)
    )
    cols = tbl.columns
    if not matched and name.endswith("_pkey") and any(c.primary_key for c in cols):
        cols = tuple(replace(c, primary_key=False) for c in cols)
        matched = True
    if not matched:
        raise MigrationError(
            f"Cannot apply drop_constraint: constraint {name!r} not found on {table!r}"
        )
    return _with_table(
        snap,
        replace(
            tbl,
            columns=cols,
            foreign_keys=fks,
            unique_constraints=uqs,
            checks=chks,
            temporal_constraints=tcs,
        ),
    )


def _apply_validate_constraint(snap: SchemaSnapshot, table: str, name: str) -> SchemaSnapshot:
    tbl = _require_table(snap, table, "validate_constraint")
    new_cols = tuple(
        replace(c, not_null_validated=True) if c.not_null_constraint == name else c
        for c in tbl.columns
    )
    new_fks = tuple(replace(f, validated=True) if f.name == name else f for f in tbl.foreign_keys)
    new_chks = tuple(replace(c, validated=True) if c.name == name else c for c in tbl.checks)
    return _with_table(snap, replace(tbl, columns=new_cols, foreign_keys=new_fks, checks=new_chks))


def apply_op(snapshot: SchemaSnapshot, op: MigrationOp) -> SchemaSnapshot:
    """Pure in-memory schema replay applying one `MigrationOp` with strict preconditions (`JQ2`)."""
    match op:
        case CreateTable(table=tbl, defer_fks=defer):
            if tbl.name in snapshot.tables:
                raise MigrationError(f"Cannot apply create_table: {tbl.name!r} already exists")
            defer_set = set(defer)
            created = (
                replace(
                    tbl,
                    foreign_keys=tuple(fk for fk in tbl.foreign_keys if fk.name not in defer_set),
                )
                if defer_set
                else tbl
            )
            return _with_table(snapshot, created)

        case DropTable(table=t):
            _require_table(snapshot, t, "drop_table")
            tables = {k: v for k, v in snapshot.tables.items() if k != t}
            return SchemaSnapshot(schema=snapshot.schema, tables=tables)

        case RenameTable(old_name=old, new_name=new):
            return _apply_rename_table(snapshot, old, new)

        case AddColumn(table=t, column=col):
            tbl = _require_table(snapshot, t, "add_column")
            if col.name in tbl.column_map():
                raise MigrationError(f"Cannot apply add_column: {t}.{col.name} already exists")
            return _with_table(snapshot, replace(tbl, columns=(*tbl.columns, col)))

        case DropColumn(table=t, column=c):
            tbl = _require_table(snapshot, t, "drop_column")
            if c not in tbl.column_map():
                raise MigrationError(f"Cannot apply drop_column: {t}.{c} does not exist")
            new_cols = tuple(col for col in tbl.columns if col.name != c)
            new_idxs = tuple(idx for idx in tbl.indexes if c not in idx.columns)
            return _with_table(snapshot, replace(tbl, columns=new_cols, indexes=new_idxs))

        case RenameColumn(table=t, old_name=old, new_name=new):
            return _apply_rename_column(snapshot, t, old, new)

        case AlterColumnType(table=t, column=c, new_type=new_ty):
            tbl = _require_table(snapshot, t, "alter_column_type")
            if c not in tbl.column_map():
                raise MigrationError(f"Cannot apply alter_column_type: {t}.{c} does not exist")
            norm_ty = normalize_pg_type(new_ty)
            new_cols = tuple(
                replace(col, pg_type=norm_ty) if col.name == c else col for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case AlterColumnExpression(table=t, column=c, new_expr=expr, stored=stored):
            tbl = _require_table(snapshot, t, "alter_column_expression")
            if c not in tbl.column_map():
                raise MigrationError(
                    f"Cannot apply alter_column_expression: {t}.{c} does not exist"
                )
            norm = normalize_sql_expr(expr) or expr
            new_cols = tuple(
                replace(col, generated_expr=norm, generated_stored=stored) if col.name == c else col
                for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case AddColumnIdentity(table=t, column=c):
            tbl = _require_table(snapshot, t, "add_column_identity")
            cur_col = tbl.column_map().get(c)
            if cur_col is None:
                raise MigrationError(f"Cannot apply add_column_identity: {t}.{c} does not exist")
            if cur_col.default_sql is not None:
                raise MigrationError(
                    f"Cannot apply add_column_identity on {t}.{c}: column still has a DEFAULT"
                )
            new_cols = tuple(
                replace(col, identity=True) if col.name == c else col for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case DropColumnIdentity(table=t, column=c):
            tbl = _require_table(snapshot, t, "drop_column_identity")
            if c not in tbl.column_map():
                raise MigrationError(f"Cannot apply drop_column_identity: {t}.{c} does not exist")
            new_cols = tuple(
                replace(col, identity=False) if col.name == c else col for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case SetColumnDefault(table=t, column=c, default_sql=def_sql):
            tbl = _require_table(snapshot, t, "set_column_default")
            if c not in tbl.column_map():
                raise MigrationError(f"Cannot apply set_column_default: {t}.{c} does not exist")
            norm_def = normalize_sql_expr(def_sql)
            new_cols = tuple(
                replace(col, default_sql=norm_def) if col.name == c else col for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case DropColumnDefault(table=t, column=c):
            tbl = _require_table(snapshot, t, "drop_column_default")
            if c not in tbl.column_map():
                raise MigrationError(f"Cannot apply drop_column_default: {t}.{c} does not exist")
            new_cols = tuple(
                replace(col, default_sql=None) if col.name == c else col for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case SetNotNull(table=t, column=c, constraint_name=cname):
            tbl = _require_table(snapshot, t, "set_not_null")
            if c not in tbl.column_map():
                raise MigrationError(f"Cannot apply set_not_null: {t}.{c} does not exist")
            eff_name = cname or clamp_pg_ident(f"{t}_{c}_not_null")
            new_cols = tuple(
                replace(col, nullable=False, not_null_constraint=eff_name, not_null_validated=True)
                if col.name == c
                else col
                for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case DropNotNull(table=t, column=c):
            tbl = _require_table(snapshot, t, "drop_not_null")
            if c not in tbl.column_map():
                raise MigrationError(f"Cannot apply drop_not_null: {t}.{c} does not exist")
            new_cols = tuple(
                replace(col, nullable=True, not_null_constraint=None, not_null_validated=True)
                if col.name == c
                else col
                for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case AddForeignKey(table=t, fk=fk):
            tbl = _require_table(snapshot, t, "add_foreign_key")
            fks = tuple(
                sorted((*tbl.foreign_keys, replace(fk, validated=True)), key=lambda f: f.name)
            )
            return _with_table(snapshot, replace(tbl, foreign_keys=fks))

        case AddCheck(table=t, check=chk):
            tbl = _require_table(snapshot, t, "add_check")
            chks = tuple(sorted((*tbl.checks, replace(chk, validated=True)), key=lambda c: c.name))
            return _with_table(snapshot, replace(tbl, checks=chks))

        case AddUnique(table=t, unique=uq):
            tbl = _require_table(snapshot, t, "add_unique")
            uqs = tuple(sorted((*tbl.unique_constraints, uq), key=lambda u: u.name))
            return _with_table(snapshot, replace(tbl, unique_constraints=uqs))

        case AddPrimaryKey(table=t, columns=pk_cols):
            tbl = _require_table(snapshot, t, "add_primary_key")
            col_set = set(pk_cols)
            missing = col_set - set(tbl.column_map())
            if missing:
                raise MigrationError(
                    f"Cannot apply add_primary_key on {t}: missing columns {sorted(missing)}"
                )
            new_cols = tuple(
                replace(col, primary_key=True, nullable=False) if col.name in col_set else col
                for col in tbl.columns
            )
            return _with_table(snapshot, replace(tbl, columns=new_cols))

        case AddTemporalConstraint(table=t, temporal=tc):
            tbl = _require_table(snapshot, t, "add_temporal_constraint")
            tcs = tuple(sorted((*tbl.temporal_constraints, tc), key=lambda x: x.name))
            return _with_table(snapshot, replace(tbl, temporal_constraints=tcs))

        case DropConstraint(table=t, name=name):
            return _apply_drop_constraint(snapshot, t, name)

        case ValidateConstraint(table=t, name=name):
            return _apply_validate_constraint(snapshot, t, name)

        case CreateIndex(table=t, index=idx):
            tbl = _require_table(snapshot, t, "create_index")
            idxs = tuple(sorted((*tbl.indexes, replace(idx, valid=True)), key=lambda i: i.name))
            return _with_table(snapshot, replace(tbl, indexes=idxs))

        case DropIndex(table=t, name=name):
            tbl = _require_table(snapshot, t, "drop_index")
            new_idxs = tuple(i for i in tbl.indexes if i.name != name)
            if len(new_idxs) == len(tbl.indexes):
                raise MigrationError(f"Cannot apply drop_index: index {name!r} not found on {t!r}")
            return _with_table(snapshot, replace(tbl, indexes=new_idxs))

        case SyncTypeTable(table=t, seeds=seeds):
            tbl = _require_table(snapshot, t, "sync_type_table")
            return _with_table(snapshot, replace(tbl, type_seeds=tuple(sorted(seeds))))

        case (
            CreateSchema()
            | DropSchema()
            | RestartIdentity()
            | AnalyzeTable()
            | EnableRls()
            | CreatePolicy()
            | GrantSchema()
            | RunPython()
        ):
            return snapshot

        case _:
            assert_never(op)


def apply_ops(snapshot: SchemaSnapshot, ops: Sequence[MigrationOp]) -> SchemaSnapshot:
    """Apply an ordered sequence of `MigrationOp`s to `snapshot` in memory."""
    cur = snapshot
    for op in ops:
        cur = apply_op(cur, op)
    return cur
