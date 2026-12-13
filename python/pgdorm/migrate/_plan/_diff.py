from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Protocol

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    DriftItem,
    DriftReport,
    FkSnapshot,
    IndexSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    extract_default_func_names,
    normalize_sql_sig,
)
from pgdorm.migrate._plan._diff_objects import (
    diff_new_tables,
    diff_programmable_objects,
    diff_table_comments,
    diff_table_indexes,
    diff_table_seeds,
    topo_sort_tables,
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
    AlterConstraintEnforced,
    CreateOrReplaceFunction,
    CreateSchema,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropColumnIdentity,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropTable,
    MigrationOp,
    RenameConstraint,
    SetColumnDefault,
    SetComment,
    SetNotNull,
    SetTablePersistence,
    ValidateConstraint,
    op_target_table,
)
from pgdorm.migrate._plan._ops_misc import extension_ops
from pgdorm.migrate._plan._order import expr_referenced_columns, order_ops_by_dependencies
from pgdorm.migrate.enums import CommentPolicy, ConstraintKind
from pgdorm.model import auto_pk_ident


def detect_potential_renames(
    current: SchemaSnapshot, desired: SchemaSnapshot
) -> tuple[tuple[str, str, str], ...]:
    """Return `(table, old_col, new_col)` hints where a dropped & added column share PG type."""
    hints: list[tuple[str, str, str]] = []
    for tname in sorted(set(current.tables) & set(desired.tables)):
        cur_cols, des_cols = current.tables[tname].column_map(), desired.tables[tname].column_map()
        dropped = [cur_cols[n] for n in sorted(set(cur_cols) - set(des_cols))]
        added = [des_cols[n] for n in sorted(set(des_cols) - set(cur_cols))]
        used_added: set[str] = set()
        for old_c in dropped:
            matches = [
                new_c
                for new_c in added
                if new_c.name not in used_added
                and new_c.pg_type == old_c.pg_type
                and new_c.nullable == old_c.nullable
            ]
            if len(matches) == 1:
                used_added.add(matches[0].name)
                hints.append((tname, old_c.name, matches[0].name))
    return tuple(hints)


def _diff_column_identity_and_default(
    tname: str, old: ColumnSnapshot, col: ColumnSnapshot, cmp_col: ColumnSnapshot
) -> list[MigrationOp]:
    if col.server_managed and not col.identity and col.default_sql is None:
        return []
    ops: list[MigrationOp] = []
    if not old.identity and col.identity:
        if old.default_sql is not None:
            ops.append(DropColumnDefault(table=tname, column=col.name))
        ops.append(AddColumnIdentity(table=tname, column=col.name))
    elif old.identity and not col.identity:
        ops.append(DropColumnIdentity(table=tname, column=col.name))
    if old.default_sql != cmp_col.default_sql and not col.identity and col.generated_expr is None:
        ops.append(
            DropColumnDefault(table=tname, column=col.name)
            if col.default_sql is None
            else SetColumnDefault(table=tname, column=col.name, default_sql=col.default_sql)
        )
    return ops


def _diff_generated_column(
    tname: str,
    old: ColumnSnapshot,
    col: ColumnSnapshot,
    cmp_col: ColumnSnapshot,
    *,
    cur_col_names: set[str],
    altered_type_cols: set[str],
) -> tuple[list[MigrationOp], bool]:
    """Diff generated column expression/storage; returns `(ops, replaced_by_drop_add)`."""
    gen_depends_on_altered = old.generated_expr is not None and bool(
        expr_referenced_columns(old.generated_expr, cur_col_names) & altered_type_cols
    )
    if (
        normalize_sql_sig(old.generated_expr) == normalize_sql_sig(cmp_col.generated_expr)
        and old.generated_stored == col.generated_stored
        and not gen_depends_on_altered
    ):
        return [], False
    if (
        old.generated_expr is not None
        and col.generated_expr is not None
        and old.generated_stored == col.generated_stored
        and not gen_depends_on_altered
    ):
        return [
            AlterColumnExpression(
                table=tname,
                column=col.name,
                old_expr=old.generated_expr,
                new_expr=col.generated_expr,
                stored=col.generated_stored,
            )
        ], False
    return [DropColumn(table=tname, column=col.name), AddColumn(table=tname, column=col)], True


def _diff_column_nullability(
    tname: str, old: ColumnSnapshot, col: ColumnSnapshot
) -> list[MigrationOp]:
    if old.nullable and not col.nullable:
        return [SetNotNull(table=tname, column=col.name, constraint_name=col.not_null_constraint)]
    if not old.nullable and col.nullable:
        return [DropNotNull(table=tname, column=col.name)]
    ops: list[MigrationOp] = []
    if not old.nullable and not col.nullable and old.not_null_constraint is not None:
        raw_nn = f"{tname.rsplit('.', 1)[-1]}_{col.name}_not_null"
        pg_default_nn = clamp_pg_ident(raw_nn)
        des_nn = col.not_null_constraint or pg_default_nn
        eff_name = old.not_null_constraint
        is_pg_default = eff_name == pg_default_nn or (
            len(raw_nn) > 63 and eff_name.endswith("_not_null")
        )
        if eff_name != des_nn and not is_pg_default:
            ops.append(
                RenameConstraint(table=tname, old_name=old.not_null_constraint, new_name=des_nn)
            )
            eff_name = des_nn
        if not old.not_null_validated:
            ops.append(ValidateConstraint(table=tname, name=eff_name))
    return ops


_DEFAULT_TEMPORAL_PRECISION: frozendict[str, str] = frozendict(
    {
        "timestamp(6) with time zone": "timestamp with time zone",
        "timestamp(6) without time zone": "timestamp without time zone",
        "time(6) without time zone": "time without time zone",
        "time(6) with time zone": "time with time zone",
    }
)


def _pg_types_equal(old_ty: str, new_ty: str, *, schema: str) -> bool:
    if old_ty == new_ty:
        return True
    if old_ty.endswith("[]") != new_ty.endswith("[]"):
        return False
    old_base = _DEFAULT_TEMPORAL_PRECISION.get(old_ty.removesuffix("[]"), old_ty.removesuffix("[]"))
    new_base = _DEFAULT_TEMPORAL_PRECISION.get(new_ty.removesuffix("[]"), new_ty.removesuffix("[]"))
    return (old_base if "." in old_base else f"{schema}.{old_base}") == (
        new_base if "." in new_base else f"{schema}.{new_base}"
    )


def _diff_existing_column(
    tname: str,
    old: ColumnSnapshot,
    col: ColumnSnapshot,
    cmp_col: ColumnSnapshot,
    *,
    schema: str,
    cur_col_names: set[str],
    altered_type_cols: set[str],
) -> list[MigrationOp]:
    gen_ops, replaced = _diff_generated_column(
        tname,
        old,
        col,
        cmp_col,
        cur_col_names=cur_col_names,
        altered_type_cols=altered_type_cols,
    )
    if replaced:
        return gen_ops
    ops: list[MigrationOp] = list(gen_ops)
    if not _pg_types_equal(old.pg_type, col.pg_type, schema=schema):
        ops.append(
            AlterColumnType(
                table=tname, column=col.name, old_type=old.pg_type, new_type=col.pg_type
            )
        )
    ops.extend(_diff_column_identity_and_default(tname, old, col, cmp_col))
    ops.extend(_diff_column_nullability(tname, old, col))
    return ops


def diff_table_columns(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str = "public",
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_cols = cur.column_map()
    canon_cols = canon_des.column_map() if canon_des is not None else None
    deferred_generated_cols: list[ColumnSnapshot] = []
    for col in des.columns:
        if col.name not in cur_cols:
            if col.generated_expr is not None:
                deferred_generated_cols.append(col)
            else:
                ops.append(AddColumn(table=tname, column=col))

    altered_type_cols = {
        col.name
        for col in des.columns
        if (old := cur_cols.get(col.name)) is not None
        and old.generated_expr is None
        and col.generated_expr is None
        and not _pg_types_equal(old.pg_type, col.pg_type, schema=schema)
    }
    cur_col_names = set(cur_cols)
    for col in des.columns:
        if (old := cur_cols.get(col.name)) is None:
            continue
        ops.extend(
            _diff_existing_column(
                tname,
                old,
                col,
                canon_cols[col.name] if canon_cols is not None else col,
                schema=schema,
                cur_col_names=cur_col_names,
                altered_type_cols=altered_type_cols,
            )
        )
    ops.extend(AddColumn(table=tname, column=col) for col in deferred_generated_cols)
    return ops


type _FkSig = tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, bool, bool]


def _fk_sig(fk: FkSnapshot, default_schema: str) -> _FkSig:
    return (
        fk.columns,
        fk.ref_schema or default_schema,
        fk.ref_table,
        fk.ref_columns,
        (fk.on_delete or "").upper() or None,
        fk.deferrable,
        fk.initially_deferred,
    )


def _check_sig(chk: CheckSnapshot) -> str:
    return normalize_sql_sig(chk.expr_sql) or chk.expr_sql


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


def _diff_by_sig[T: _NamedSnapshot, S](
    tname: str,
    cur_items: Sequence[T],
    des_items: Sequence[T],
    *,
    sig_fn: Callable[[T], S],
    kind: ConstraintKind,
    preserved: frozenset[str],
    add_fn: Callable[[T], MigrationOp],
    match_fn: Callable[[T, T], list[MigrationOp]],
) -> list[MigrationOp]:
    cur_by_sig = {sig_fn(x): x for x in cur_items}
    des_by_sig = {sig_fn(x): x for x in des_items}
    ops: list[MigrationOp] = []
    for sig, cur_x in cur_by_sig.items():
        if sig in des_by_sig:
            ops.extend(match_fn(cur_x, des_by_sig[sig]))
        elif cur_x.name not in preserved:
            ops.append(DropConstraint(table=tname, name=cur_x.name, constraint_kind=kind))
    ops.extend(add_fn(des_x) for sig, des_x in des_by_sig.items() if sig not in cur_by_sig)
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
            sig_fn=lambda f: _fk_sig(f, schema),
            kind=ConstraintKind.FK,
            preserved=preserved,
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
        *_diff_by_sig(
            tname,
            cur.unique_constraints,
            des.unique_constraints,
            sig_fn=lambda u: (u.columns, u.nulls_not_distinct),
            kind=ConstraintKind.UNIQUE,
            preserved=preserved,
            add_fn=lambda u: AddUnique(table=tname, unique=u, transactional_only=is_part),
            match_fn=lambda old, new: _rename_only(tname, old.name, new.name),
        ),
        *_diff_checks(tname, cur, des, canon_des, preserved),
        *_diff_by_sig(
            tname,
            cur.temporal_constraints,
            des.temporal_constraints,
            sig_fn=lambda t: (t.columns, t.range_column, t.is_primary_key),
            kind=ConstraintKind.TEMPORAL,
            preserved=preserved,
            add_fn=lambda t: AddTemporalConstraint(table=tname, temporal=t),
            match_fn=lambda old, new: _rename_only(tname, old.name, new.name),
        ),
    ]


def _diff_existing_table(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str,
    canon_des: TableSnapshot | None = None,
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED,
) -> list[MigrationOp]:
    if cur.partition_by != des.partition_by:
        return [DropTable(table=tname), CreateTable(table=des)]
    ops: list[MigrationOp] = []
    if cur.unlogged != des.unlogged:
        ops.append(SetTablePersistence(table=tname, unlogged=des.unlogged))
    is_part = des.partition_by is not None
    des_cols = des.column_map()

    # Repair leftover invalid concurrent indexes before altering columns.
    cur_valid_indexes: list[IndexSnapshot] = []
    for idx in cur.indexes:
        if not idx.valid:
            ops.append(DropIndex(table=tname, name=idx.name, partitioned=is_part))
        else:
            cur_valid_indexes.append(idx)

    ops.extend(diff_table_columns(tname, cur, des, schema=schema, canon_des=canon_des))
    ops.extend(
        diff_table_constraints(tname, cur, des, schema=schema, canon_des=canon_des, is_part=is_part)
    )
    dropped_col_names = {c.name for c in cur.columns if c.name not in des_cols}
    ops.extend(
        diff_table_indexes(
            tname,
            cur_valid_indexes,
            des,
            dropped_col_names=dropped_col_names,
            is_part=is_part,
            canon_des=canon_des,
        )
    )
    ops.extend(
        DropColumn(table=tname, column=c.name) for c in cur.columns if c.name not in des_cols
    )
    ops.extend(diff_table_seeds(tname, cur, des))
    ops.extend(diff_table_comments(tname, cur, des, comment_policy=comment_policy))
    return ops


def _table_index_func_names(desired: SchemaSnapshot) -> frozenset[str]:
    names: set[str] = set()
    for tbl in desired.tables.values():
        for idx in tbl.indexes:
            for expr in idx.exprs:
                if expr:
                    names.update(
                        f"{sch}.{fn}" if sch else fn for sch, fn in extract_default_func_names(expr)
                    )
    return frozenset(names)


def _split_pre_table_functions(
    post_prog_ops: Sequence[MigrationOp], desired: SchemaSnapshot
) -> tuple[list[MigrationOp], list[MigrationOp]]:
    idx_fns = _table_index_func_names(desired)
    if not idx_fns:
        return [], list(post_prog_ops)
    pre: list[MigrationOp] = []
    rest: list[MigrationOp] = []
    for op in post_prog_ops:
        if isinstance(op, CreateOrReplaceFunction) and (
            op.name.lower() in idx_fns or f"{op.schema.lower()}.{op.name.lower()}" in idx_fns
        ):
            pre.append(op)
        else:
            rest.append(op)
    return pre, rest


def diff_snapshots(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED,
) -> tuple[MigrationOp, ...]:
    """Compute ordered declarative `MigrationOp`s transforming `current` into `desired`."""
    existing_schemas = set(current.schemas) | {
        t.schema or current.schema for t in current.tables.values()
    }
    ops: list[MigrationOp] = [
        CreateSchema(schema=sch, if_not_exists=True)
        for sch in sorted(desired.schemas)
        if sch != "public" and sch not in existing_schemas
    ]
    ops.extend(extension_ops(current, desired))
    schema = desired.schema

    new_table_names = sorted(set(desired.tables) - set(current.tables))
    dropped_table_names = sorted(set(current.tables) - set(desired.tables))
    shared_table_names = sorted(set(desired.tables) & set(current.tables))

    if desired.schema_comment != current.schema_comment and (
        desired.schema_comment is not None or comment_policy is CommentPolicy.MANAGE
    ):
        ops.append(SetComment(kind="schema", comment=desired.schema_comment))

    pre_prog_drops, post_prog_ops = diff_programmable_objects(
        current, desired, canonical_desired=canonical_desired
    )
    pre_table_fns, post_prog_ops = _split_pre_table_functions(post_prog_ops, desired)
    ops.extend(pre_table_fns)

    if new_table_names:
        ops.extend(diff_new_tables({n: desired.tables[n] for n in new_table_names}, schema=schema))
        for n in new_table_names:
            ops.extend(
                diff_table_comments(n, None, desired.tables[n], comment_policy=comment_policy)
            )

    for tname in shared_table_names:
        canon_tbl = canonical_desired.tables[tname] if canonical_desired is not None else None
        cur, des = current.tables[tname], desired.tables[tname]
        ops.extend(
            _diff_existing_table(
                tname,
                cur,
                des,
                schema=des.schema or schema,
                canon_des=canon_tbl,
                comment_policy=comment_policy,
            )
        )

    ops.extend(pre_prog_drops)
    if dropped_table_names:
        drop_order, _ = topo_sort_tables(
            {n: current.tables[n] for n in dropped_table_names}, schema=schema
        )
        for tname in reversed(drop_order):
            dtbl = current.tables[tname]
            ops.append(DropTable(table=dtbl.name, schema=dtbl.schema))

    ops.extend(post_prog_ops)
    return tuple(order_ops_by_dependencies(ops, schema=schema, current=current))


def detect_drift(recorded: SchemaSnapshot, live: SchemaSnapshot) -> DriftReport:
    # Extensions are create-only: drift is a recorded extension missing live, never an extra one.
    tables_only = replace(live, extensions=recorded.extensions)
    ops = (*extension_ops(live, recorded), *diff_snapshots(recorded, tables_only))
    bare_counts = Counter(k.rsplit(".", 1)[-1] for k in set(recorded.tables) | set(live.tables))

    def _drift_table(raw: str | None) -> str:
        bare = (raw or "").rsplit(".", 1)[-1]
        return raw if raw and bare_counts[bare] > 1 else bare

    items = [
        DriftItem(
            kind=op.op_kind,
            table=_drift_table(op_target_table(op)),
            detail=f"Live DB differs from last recorded snapshot ({op.op_kind})",
        )
        for op in ops
        if not isinstance(op, ValidateConstraint)
        and not (isinstance(op, DropIndex) and (op.table, op.name) in live.invalid_indexes)
    ]
    for tname in sorted(set(recorded.tables) & set(live.tables)):
        rec_t, live_t = recorded.tables[tname], live.tables[tname]
        dtbl = _drift_table(tname)
        if rec_t.type_seeds and not live_t.type_seeds:
            items.append(
                DriftItem(
                    kind="sync_type_table",
                    table=dtbl,
                    detail="TypeTable rows differ from last recorded snapshot (all rows missing)",
                )
            )
        if (rec_t.rls_enabled, rec_t.rls_forced) != (live_t.rls_enabled, live_t.rls_forced):
            items.append(
                DriftItem(
                    kind="enable_rls",
                    table=dtbl,
                    detail="Row-level security state differs from last recorded snapshot",
                )
            )
        if rec_t.policies != live_t.policies:
            items.append(
                DriftItem(
                    kind="create_policy",
                    table=dtbl,
                    detail="Row-level security policies differ from last recorded snapshot",
                )
            )
    return DriftReport(
        schema=live.schema,
        items=tuple(items),
        invalid_indexes=live.invalid_indexes,
        unvalidated_constraints=live.unvalidated_constraints,
    )
