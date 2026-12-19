from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from graphlib import CycleError, TopologicalSorter
from typing import Protocol

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    DriftItem,
    DriftReport,
    ExcludeSnapshot,
    FkSnapshot,
    GrantSnapshot,
    IndexSnapshot,
    PolicySnapshot,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    normalize_sql_sig,
    normalize_storage_param_value,
)
from pgdorm.migrate._plan._op_base import index_include, index_opclasses, normalize_index_order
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
    CreateSchema,
    CreateTable,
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
    MigrationOp,
    RenameConstraint,
    RenameIndex,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
    SetColumnDefault,
    SetComment,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_misc import build_sync_type_table_diff, extension_ops
from pgdorm.migrate._plan._ops_rbac import role_ops
from pgdorm.migrate._plan._order import expr_referenced_columns, order_ops_by_dependencies
from pgdorm.migrate.enums import ConstraintKind
from pgdorm.model import DefaultPrivilegeObject, auto_nn_ident, auto_pk_ident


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


def _diff_column_default(
    tname: str, old: ColumnSnapshot, col: ColumnSnapshot, cmp_col: ColumnSnapshot
) -> list[MigrationOp]:
    if col.server_managed and not col.identity and col.default_sql is None:
        return []
    if old.default_sql != cmp_col.default_sql and not col.identity and col.generated_expr is None:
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
    ops: list[MigrationOp] = list(gen_ops)
    if not _pg_types_equal(old.pg_type, col.pg_type, schema=schema):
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
    for col in deferred_generated_cols:
        ops.extend(_add_column_ops(tname, col))
    return ops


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


def _index_sig(idx: IndexSnapshot) -> _IdxSig:
    exprs = tuple(normalize_sql_sig(e) for e in idx.exprs)
    cols = tuple(
        "" if (i < len(exprs) and exprs[i] is not None) else c for i, c in enumerate(idx.columns)
    )
    storage = tuple(
        sorted((k.lower(), normalize_storage_param_value(v)) for k, v in idx.storage_params)
    )
    return (
        cols,
        tuple(normalize_index_order(o).value for o in idx.column_orders),
        idx.unique,
        idx.nulls_not_distinct,
        normalize_sql_sig(idx.where_sql),
        idx.using.lower(),
        index_opclasses(idx),
        index_include(idx),
        exprs,
        storage,
    )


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
        ops.append(DisableRls(table=tname, disable=True, no_force=cur.rls_forced))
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


_GRANT_ALL_TABLE = ("DELETE", "INSERT", "REFERENCES", "SELECT", "TRIGGER", "TRUNCATE", "UPDATE")
_GRANT_ALL_SEQ = ("SELECT", "UPDATE", "USAGE")


def _index_grants(
    grants: Sequence[GrantSnapshot],
) -> dict[tuple[str, str, str, str | None], set[str]]:
    out: dict[tuple[str, str, str, str | None], set[str]] = defaultdict(set)
    for g in grants:
        bucket = out[(g.role, g.target_kind, g.schema, g.table)]
        for raw in g.privileges:
            up = raw.upper()
            if up == "ALL":
                bucket.update(_GRANT_ALL_TABLE if "table" in g.target_kind else _GRANT_ALL_SEQ)
            else:
                bucket.add(up)
    return out


def _grant_op(
    kind: str,
    role: str,
    sch: str,
    tbl: str | None,
    privs: tuple[str, ...],
    *,
    revoke: bool,
) -> MigrationOp:
    if kind == "schema":
        return (
            RevokeSchema(schema=sch, role=role, privileges=privs)
            if revoke
            else GrantSchema(schema=sch, role=role, privileges=privs)
        )
    if kind == "table":
        tref = f"{sch}.{tbl}" if sch != "public" else (tbl or "")
        return (
            RevokeTable(table=tref, role=role, privileges=privs)
            if revoke
            else GrantTable(table=tref, role=role, privileges=privs)
        )
    if kind == "sequences":
        return (
            RevokeSchemaSequences(schema=sch, role=role, privileges=privs)
            if revoke
            else GrantSchemaSequences(schema=sch, role=role, privileges=privs)
        )
    obj_kind = (
        DefaultPrivilegeObject.TABLES
        if kind == "default_tables"
        else DefaultPrivilegeObject.SEQUENCES
    )
    return AlterDefaultPrivileges(
        schema=sch, role=role, object_kind=obj_kind, privileges=privs, revoke=revoke
    )


def _diff_grants(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    dropped_table_keys: set[tuple[str, str]],
) -> list[MigrationOp]:
    if not current.grants and not desired.grants:
        return []
    cur_map = _index_grants(current.grants)
    des_map = _index_grants(desired.grants)
    ops: list[MigrationOp] = []
    all_keys = sorted(
        set(cur_map) | set(des_map),
        key=lambda k: (k[0], k[1], k[2], k[3] or ""),
    )
    for role, kind, sch, tbl in all_keys:
        cur_p = cur_map.get((role, kind, sch, tbl), set())
        des_p = des_map.get((role, kind, sch, tbl), set())
        if missing := tuple(sorted(des_p - cur_p)):
            ops.append(_grant_op(kind, role, sch, tbl, missing, revoke=False))
        if extra := tuple(sorted(cur_p - des_p)):
            if kind == "table" and (sch, tbl or "") in dropped_table_keys:
                continue
            ops.append(_grant_op(kind, role, sch, tbl, extra, revoke=True))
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


def diff_table_indexes(
    tname: str,
    cur_valid_indexes: list[IndexSnapshot],
    des: TableSnapshot,
    *,
    dropped_col_names: set[str],
    is_part: bool,
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    des_by_name = {i.name: i for i in des.indexes}
    cmp_indexes = canon_des.indexes if canon_des is not None else des.indexes
    cur_idx_by_sig = {_index_sig(i): i for i in cur_valid_indexes}
    des_idx_by_sig = {_index_sig(i): des_by_name.get(i.name, i) for i in cmp_indexes}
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


def _diff_existing_table(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str,
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    if cur.partition_by != des.partition_by:
        return [
            DropTable(table=tname),
            CreateTable(table=des),
            *_comment_ops_for_new_table(tname, des),
            *_rls_ops_for_new_table(tname, des),
        ]
    ops: list[MigrationOp] = []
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
    ops.extend(
        build_sync_type_table_diff(
            tname, cur.type_seeds, des.type_seeds, _pk_col_for_type_table(des)
        )
    )
    ops.extend(_diff_table_rls(tname, cur, des, canon_des))
    if cur.comment != des.comment:
        ops.append(SetComment(table=tname, comment=des.comment))
    return ops


def diff_snapshots(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    extension_schemas: Mapping[str, str] = frozendict(),
) -> tuple[MigrationOp, ...]:
    """Compute ordered declarative `MigrationOp`s transforming `current` into `desired`."""
    existing_schemas = set(current.schemas) | {
        t.schema or current.schema for t in current.tables.values()
    }
    ops: list[MigrationOp] = [
        *role_ops(current, desired),
        *(
            CreateSchema(schema=sch, if_not_exists=True)
            for sch in sorted(desired.schemas)
            if sch != "public" and sch not in existing_schemas
        ),
    ]
    ops.extend(extension_ops(current, desired, extension_schemas=extension_schemas))
    schema = desired.schema

    new_table_names = sorted(set(desired.tables) - set(current.tables))
    dropped_table_names = sorted(set(current.tables) - set(desired.tables))
    shared_table_names = sorted(set(desired.tables) & set(current.tables))

    if new_table_names:
        ops.extend(diff_new_tables({n: desired.tables[n] for n in new_table_names}, schema=schema))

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
            )
        )

    dropped_table_keys: set[tuple[str, str]] = set()
    if dropped_table_names:
        drop_order, _ = topo_sort_tables(
            {n: current.tables[n] for n in dropped_table_names}, schema=schema
        )
        for tname in reversed(drop_order):
            dtbl = current.tables[tname]
            dropped_table_keys.add((dtbl.schema or current.schema, dtbl.name))
            ops.append(DropTable(table=dtbl.name, schema=dtbl.schema))

    ops.extend(_diff_grants(current, desired, dropped_table_keys))
    return tuple(order_ops_by_dependencies(ops, schema=schema, current=current))


def detect_drift(recorded: SchemaSnapshot, live: SchemaSnapshot) -> DriftReport:
    # Extensions and roles are create-only: drift is a recorded one missing live.
    tables_only = replace(live, extensions=recorded.extensions, roles=recorded.roles)
    ops = (
        *extension_ops(live, recorded),
        *role_ops(live, recorded),
        *diff_snapshots(recorded, tables_only),
    )
    bare_counts = Counter(k.rsplit(".", 1)[-1] for k in set(recorded.tables) | set(live.tables))

    def _drift_table(raw: str | None) -> str:
        bare = (raw or "").rsplit(".", 1)[-1]
        return raw if raw and bare_counts[bare] > 1 else bare

    items = [
        DriftItem(
            kind=op.op_kind,
            table=_drift_table(op.target_table),
            detail=f"Live DB differs from last recorded snapshot ({op.op_kind})",
        )
        for op in ops
        if not isinstance(op, ValidateConstraint)
        and not (isinstance(op, DropIndex) and (op._table_str(), op.name) in live.invalid_indexes)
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
    return DriftReport(
        schema=live.schema,
        items=tuple(items),
        invalid_indexes=live.invalid_indexes,
        unvalidated_constraints=live.unvalidated_constraints,
    )
