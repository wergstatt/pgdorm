"""Column diffing, FK topological sorting, and new-table operation builders."""

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from pgdorm._compat import frozendict
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    MigrationError,
    TableSnapshot,
    clamp_pg_ident,
    normalize_collation,
    normalize_pg_type_for_schema,
    normalize_sql_sig,
    peel_array_suffix,
    split_type_schema,
)
from pgdorm.migrate._plan._ops import (
    AddColumn,
    AddForeignKey,
    AlterColumnExpression,
    AlterColumnType,
    CreatePolicy,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropNotNull,
    EnableRls,
    MigrationOp,
    RenameConstraint,
    SetColumnDefault,
    SetComment,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
)
from pgdorm.migrate._plan._order import expr_referenced_columns
from pgdorm.model import auto_nn_ident


def _diff_column_default(
    tname: str, old: ColumnSnapshot, col: ColumnSnapshot, cmp_col: ColumnSnapshot
) -> list[MigrationOp]:
    if col.server_managed and not col.identity and col.default_sql is None:
        return []
    if (
        normalize_sql_sig(old.default_sql) != normalize_sql_sig(cmp_col.default_sql)
        and not col.identity
        and col.generated_expr is None
    ):
        return [
            DropColumnDefault(table=tname, column=col.name)
            if col.default_sql is None
            else SetColumnDefault(table=tname, column=col.name, default_sql=col.default_sql)
        ]
    return []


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


def _is_default_not_null_name(bare: str, col_name: str, eff_name: str, des_nn: str) -> bool:
    raw_nn = f"{bare}_{col_name}_not_null"
    pg_default_nn = clamp_pg_ident(raw_nn)
    return (
        eff_name == pg_default_nn
        or (len(raw_nn) > 63 and eff_name.endswith("_not_null"))
        or (eff_name == auto_nn_ident(bare, col_name) and des_nn == pg_default_nn)
    )


def _diff_column_nullability(
    tname: str, old: ColumnSnapshot, col: ColumnSnapshot
) -> list[MigrationOp]:
    if old.nullable and not col.nullable:
        return [SetNotNull(table=tname, column=col.name, constraint_name=col.not_null_constraint)]
    if not old.nullable and col.nullable:
        return [DropNotNull(table=tname, column=col.name)]
    ops: list[MigrationOp] = []
    if not old.nullable and not col.nullable and old.not_null_constraint is not None:
        bare = tname.rsplit(".", 1)[-1]
        pg_default_nn = clamp_pg_ident(f"{bare}_{col.name}_not_null")
        des_nn = col.not_null_constraint or pg_default_nn
        eff_name = old.not_null_constraint
        if eff_name != des_nn and not _is_default_not_null_name(bare, col.name, eff_name, des_nn):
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


def _pg_types_equal(
    old_ty: str,
    new_ty: str,
    *,
    schema: str,
    extra_schemas: frozenset[str] = frozenset(),
) -> bool:
    if old_ty == new_ty:
        return True
    old_base, old_arr = peel_array_suffix(old_ty)
    new_base, new_arr = peel_array_suffix(new_ty)
    if old_arr != new_arr:
        return False
    old_base = _DEFAULT_TEMPORAL_PRECISION.get(old_base, old_base)
    new_base = _DEFAULT_TEMPORAL_PRECISION.get(new_base, new_base)
    old_nsp, old_rest = split_type_schema(old_base)
    new_nsp, new_rest = split_type_schema(new_base)
    if old_nsp is not None and new_nsp is not None:
        return old_nsp == new_nsp and old_rest == new_rest
    return normalize_pg_type_for_schema(
        old_base, table_schema=schema, extra_schemas=extra_schemas
    ) == normalize_pg_type_for_schema(new_base, table_schema=schema, extra_schemas=extra_schemas)


def _add_column_ops(tname: str, col: ColumnSnapshot) -> list[MigrationOp]:
    ops: list[MigrationOp] = [AddColumn(table=tname, column=col)]
    if col.comment is not None:
        ops.append(SetComment(table=tname, column=col.name, comment=col.comment))
    return ops


def _diff_existing_column(
    tname: str,
    old: ColumnSnapshot,
    col: ColumnSnapshot,
    cmp_col: ColumnSnapshot,
    *,
    schema: str,
    extra_schemas: frozenset[str] = frozenset(),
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
        if col.comment is not None:
            gen_ops.append(SetComment(table=tname, column=col.name, comment=col.comment))
        return gen_ops
    if old.identity != col.identity:
        raise MigrationError(
            f"Column {tname}.{col.name!r}: changing identity "
            f"({old.identity} -> {col.identity}) in place is not supported by automatic diff."
        )
    if normalize_collation(old.collation, table_schema=schema) != normalize_collation(
        col.collation, table_schema=schema
    ):
        raise MigrationError(
            f"Column {tname}.{col.name!r}: changing collation "
            f"({old.collation!r} -> {col.collation!r}) in place is not supported by automatic diff."
        )
    ops: list[MigrationOp] = list(gen_ops)
    if not _pg_types_equal(old.pg_type, col.pg_type, schema=schema, extra_schemas=extra_schemas):
        ops.append(
            AlterColumnType(
                table=tname, column=col.name, old_type=old.pg_type, new_type=col.pg_type
            )
        )
    ops.extend(_diff_column_default(tname, old, col, cmp_col))
    ops.extend(_diff_column_nullability(tname, old, col))
    if old.comment != col.comment:
        ops.append(SetComment(table=tname, column=col.name, comment=col.comment))
    return ops


def diff_table_columns(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str = "public",
    extra_schemas: frozenset[str] = frozenset(),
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
                ops.extend(_add_column_ops(tname, col))

    altered_type_cols = {
        col.name
        for col in des.columns
        if (old := cur_cols.get(col.name)) is not None
        and old.generated_expr is None
        and col.generated_expr is None
        and not _pg_types_equal(
            old.pg_type, col.pg_type, schema=schema, extra_schemas=extra_schemas
        )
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
                extra_schemas=extra_schemas,
                cur_col_names=cur_col_names,
                altered_type_cols=altered_type_cols,
            )
        )
    for col in deferred_generated_cols:
        ops.extend(_add_column_ops(tname, col))
    return ops


def _pk_col_for_type_table(tbl: TableSnapshot) -> tuple[str, str] | None:
    pks = [c for c in tbl.columns if c.primary_key]
    return (pks[0].name, pks[0].pg_type) if len(pks) == 1 else None  # pragma: no branch


def _build_fk_dep_graph(
    names: list[str], tables: dict[str, TableSnapshot], schema: str
) -> tuple[dict[str, set[str]], dict[tuple[str, str], list[str]]]:
    key_by_pair = {(tables[n].schema or schema, tables[n].name): n for n in names}
    deps: dict[str, set[str]] = {n: set() for n in names}
    fk_by_dep: dict[tuple[str, str], list[str]] = defaultdict(list)
    for name in names:
        tbl = tables[name]
        t_schema = tbl.schema or schema
        for fk in tbl.foreign_keys:
            ref_key = key_by_pair.get((fk.ref_schema or t_schema, fk.ref_table))
            if ref_key is not None and ref_key != name:
                deps[name].add(ref_key)
                fk_by_dep[(name, ref_key)].append(fk.name)
    return deps, fk_by_dep


def topo_sort_tables(
    tables: dict[str, TableSnapshot], *, schema: str
) -> tuple[list[str], dict[str, tuple[str, ...]]]:
    names = sorted(tables)
    deps, fk_by_dep = _build_fk_dep_graph(names, tables, schema)
    deferred_fks: dict[str, list[str]] = defaultdict(list)
    while True:
        sorter: TopologicalSorter[str] = TopologicalSorter({n: sorted(deps[n]) for n in names})
        try:
            sorter.prepare()
            break
        except CycleError as exc:
            path: list[str] = list(exc.args[1])
            cycle = set(path[path.index(path[-1]) : -1])
            pick = min(cycle)
            for dep in sorted(deps[pick] & cycle):
                deferred_fks[pick].extend(fk_by_dep[(pick, dep)])
                deps[pick].remove(dep)
    ordered: list[str] = []
    while sorter.is_active():
        ready = sorted(sorter.get_ready())
        ordered.extend(ready)
        sorter.done(*ready)
    return ordered, {k: tuple(sorted(set(v))) for k, v in deferred_fks.items()}


def _comment_ops_for_new_table(tname: str, tbl: TableSnapshot) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    if tbl.comment is not None:
        ops.append(SetComment(table=tname, comment=tbl.comment))
    ops.extend(
        SetComment(table=tname, column=c.name, comment=c.comment)
        for c in tbl.columns
        if c.comment is not None
    )
    return ops


def _rls_ops_for_new_table(tname: str, tbl: TableSnapshot) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    if tbl.rls_enabled:
        ops.append(EnableRls(table=tname, force=tbl.rls_forced))
    ops.extend(CreatePolicy.from_snapshot(tname, pol) for pol in tbl.policies)
    return ops


def diff_new_tables(new_map: dict[str, TableSnapshot], *, schema: str) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    create_order, deferred_map = topo_sort_tables(new_map, schema=schema)
    deferred_ops: list[AddForeignKey] = []
    for tname in create_order:
        tbl = new_map[tname]
        defer_names = deferred_map.get(tname, ())
        ops.append(CreateTable(table=tbl, defer_fks=defer_names))
        if defer_names:
            defer_set = set(defer_names)
            deferred_ops.extend(
                AddForeignKey(table=tbl.name, schema=tbl.schema, fk=fk)
                for fk in tbl.foreign_keys
                if fk.name in defer_set
            )
        if (
            tbl.type_seeds and (pk_info := _pk_col_for_type_table(tbl)) is not None
        ):  # pragma: no branch
            ops.append(
                SyncTypeTable(
                    table=tbl.name,
                    schema=tbl.schema,
                    pk_column=pk_info[0],
                    pk_pg_type=pk_info[1],
                    seeds=tbl.type_seeds,
                )
            )
        tbl_ref = f"{tbl.schema}.{tbl.name}" if tbl.schema else tbl.name
        ops.extend(_comment_ops_for_new_table(tbl_ref, tbl))
        ops.extend(_rls_ops_for_new_table(tbl_ref, tbl))
    ops.extend(deferred_ops)
    return ops
