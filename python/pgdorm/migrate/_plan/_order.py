import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from graphlib import TopologicalSorter
from typing import Literal

from pgdorm.migrate._catalog import SchemaSnapshot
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
    CreateIndex,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropConstraint,
    DropIndex,
    DropTable,
    MigrationOp,
    RenameColumn,
    RenameTable,
    RestartIdentity,
    SetNotNull,
)

type DependencyState = Literal["present", "absent"]

_IDENT_RE = re.compile(r'"([^"]+)"|\b([a-z_][a-z0-9_]*)\b', re.IGNORECASE)


def expr_referenced_columns(expr_sql: str, known_columns: set[str]) -> frozenset[str]:
    """Extract column names from `known_columns` referenced in a SQL expression."""
    found: set[str] = set()
    for m in _IDENT_RE.finditer(expr_sql):
        ident = m.group(1) or m.group(2)
        if ident in known_columns:
            found.add(ident)
    return frozenset(found)


@dataclass(frozen=True, kw_only=True, slots=True)
class OperationDependency:
    """Typed resource state produced or required by a `MigrationOp`."""

    kind: str
    schema: str
    table: str
    name: str
    state: DependencyState


def _defer_cross_op_fks(ops: list[MigrationOp], *, schema: str) -> list[MigrationOp]:
    """Defer inline FKs on new tables that target columns/UNIQUEs added to existing tables."""
    added_cols = {(schema, op.table, op.column.name) for op in ops if isinstance(op, AddColumn)}
    added_uniques = {
        (schema, op.table, op.unique.columns) for op in ops if isinstance(op, AddUnique)
    }
    if not added_cols and not added_uniques:
        return ops

    out: list[MigrationOp] = []
    extra_fks: list[AddForeignKey] = []
    for op in ops:
        if isinstance(op, CreateTable):
            defer_set = set(op.defer_fks)
            newly_deferred: list[str] = []
            for fk in op.table.foreign_keys:
                if fk.name in defer_set:
                    continue
                rs = fk.ref_schema or schema
                hits_added_col = any((rs, fk.ref_table, rc) in added_cols for rc in fk.ref_columns)
                hits_added_uq = (rs, fk.ref_table, fk.ref_columns) in added_uniques
                if hits_added_col or hits_added_uq:
                    newly_deferred.append(fk.name)
                    extra_fks.append(AddForeignKey(table=op.table.name, fk=fk))
            if newly_deferred:
                merged = tuple(sorted(defer_set | set(newly_deferred)))
                out.append(replace(op, defer_fks=merged))
                continue
        out.append(op)
    out.extend(extra_fks)
    return out


def _cols_key(cols: tuple[str, ...]) -> str:
    return ",".join(cols)


def op_provides(
    op: MigrationOp,
    schema: str,
    *,
    current: SchemaSnapshot | None = None,
) -> frozenset[OperationDependency]:
    """Return typed `OperationDependency` states produced by executing `op`."""
    out: set[OperationDependency] = set()
    match op:
        case CreateTable(table=tbl):
            out.add(
                OperationDependency(
                    kind="table", schema=schema, table=tbl.name, name="", state="present"
                )
            )
            for c in tbl.columns:
                out.add(
                    OperationDependency(
                        kind="col", schema=schema, table=tbl.name, name=c.name, state="present"
                    )
                )
            pk_cols = tuple(c.name for c in tbl.columns if c.primary_key)
            if pk_cols:
                out.add(
                    OperationDependency(
                        kind="unique",
                        schema=schema,
                        table=tbl.name,
                        name=_cols_key(pk_cols),
                        state="present",
                    )
                )
            for uq in tbl.unique_constraints:
                out.add(
                    OperationDependency(
                        kind="unique",
                        schema=schema,
                        table=tbl.name,
                        name=_cols_key(uq.columns),
                        state="present",
                    )
                )
        case DropTable(table=t):
            out.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="absent")
            )
        case RenameTable(old_name=old, new_name=new):
            out.add(
                OperationDependency(kind="table", schema=schema, table=old, name="", state="absent")
            )
            out.add(
                OperationDependency(
                    kind="table", schema=schema, table=new, name="", state="present"
                )
            )
        case AddColumn(table=t, column=col):
            out.add(
                OperationDependency(
                    kind="col", schema=schema, table=t, name=col.name, state="present"
                )
            )
        case DropColumn(table=t, column=col):
            out.add(
                OperationDependency(kind="col", schema=schema, table=t, name=col, state="absent")
            )
            if current is not None and t in current.tables:
                cur_col = current.tables[t].column_map().get(col)
                if cur_col is not None and cur_col.generated_expr is not None:
                    known = set(current.tables[t].column_map()) - {col}
                    for ref_c in expr_referenced_columns(cur_col.generated_expr, known):
                        out.add(
                            OperationDependency(
                                kind="gen_dep", schema=schema, table=t, name=ref_c, state="absent"
                            )
                        )
        case RenameColumn(table=t, old_name=old, new_name=new):
            out.add(
                OperationDependency(kind="col", schema=schema, table=t, name=old, state="absent")
            )
            out.add(
                OperationDependency(kind="col", schema=schema, table=t, name=new, state="present")
            )
        case AlterColumnType(table=t, column=c):
            out.add(
                OperationDependency(
                    kind="col_type", schema=schema, table=t, name=c, state="present"
                )
            )
        case DropColumnDefault(table=t, column=c):
            out.add(
                OperationDependency(kind="default", schema=schema, table=t, name=c, state="absent")
            )
        case AddColumnIdentity(table=t, column=c):
            out.add(
                OperationDependency(
                    kind="identity", schema=schema, table=t, name=c, state="present"
                )
            )
        case AddUnique(table=t, unique=uq):
            out.add(
                OperationDependency(
                    kind="unique",
                    schema=schema,
                    table=t,
                    name=_cols_key(uq.columns),
                    state="present",
                )
            )
        case AddPrimaryKey(table=t, columns=cols):
            out.add(
                OperationDependency(
                    kind="unique", schema=schema, table=t, name=_cols_key(cols), state="present"
                )
            )
            out.add(
                OperationDependency(kind="pk", schema=schema, table=t, name="", state="present")
            )
        case DropConstraint(table=t, name=name):
            out.add(
                OperationDependency(
                    kind="constraint", schema=schema, table=t, name=name, state="absent"
                )
            )
            if current is not None and t in current.tables:
                tbl = current.tables[t]
                for fk in tbl.foreign_keys:
                    if fk.name == name:
                        rs = fk.ref_schema or schema
                        out.add(
                            OperationDependency(
                                kind="incoming_fk",
                                schema=rs,
                                table=fk.ref_table,
                                name="",
                                state="absent",
                            )
                        )
                        for col_n in fk.columns:
                            out.add(
                                OperationDependency(
                                    kind="col_dep",
                                    schema=schema,
                                    table=t,
                                    name=col_n,
                                    state="absent",
                                )
                            )
                for uq in tbl.unique_constraints:
                    if uq.name == name:
                        for col_n in uq.columns:
                            out.add(
                                OperationDependency(
                                    kind="col_dep",
                                    schema=schema,
                                    table=t,
                                    name=col_n,
                                    state="absent",
                                )
                            )
                if name.endswith("_pkey") or tbl.primary_key_name == name:
                    out.add(
                        OperationDependency(
                            kind="pk", schema=schema, table=t, name="", state="absent"
                        )
                    )
        case DropIndex(table=t, name=name):
            out.add(
                OperationDependency(kind="index", schema=schema, table=t, name=name, state="absent")
            )
            if current is not None and t in current.tables:
                for idx in current.tables[t].indexes:
                    if idx.name == name:
                        for col_n in idx.columns:
                            out.add(
                                OperationDependency(
                                    kind="col_dep",
                                    schema=schema,
                                    table=t,
                                    name=col_n,
                                    state="absent",
                                )
                            )
        case _:
            pass
    return frozenset(out)


def op_requires(
    op: MigrationOp,
    schema: str,
    *,
    known_cols_by_table: dict[str, set[str]],
) -> frozenset[OperationDependency]:
    """Return typed `OperationDependency` states that must hold before executing `op`."""
    req: set[OperationDependency] = set()
    match op:
        case CreateTable(table=tbl, defer_fks=defer):
            defer_set = set(defer)
            req.add(
                OperationDependency(
                    kind="table", schema=schema, table=tbl.name, name="", state="absent"
                )
            )
            for fk in tbl.foreign_keys:
                if fk.name in defer_set:
                    continue
                rs = fk.ref_schema or schema
                if rs == schema and fk.ref_table == tbl.name:
                    continue
                req.add(
                    OperationDependency(
                        kind="table", schema=rs, table=fk.ref_table, name="", state="present"
                    )
                )
                for rc in fk.ref_columns:
                    req.add(
                        OperationDependency(
                            kind="col", schema=rs, table=fk.ref_table, name=rc, state="present"
                        )
                    )
                req.add(
                    OperationDependency(
                        kind="unique",
                        schema=rs,
                        table=fk.ref_table,
                        name=_cols_key(fk.ref_columns),
                        state="present",
                    )
                )
        case DropTable(table=t):
            req.add(
                OperationDependency(
                    kind="incoming_fk", schema=schema, table=t, name="", state="absent"
                )
            )
        case AddColumn(table=t, column=col):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(
                    kind="col", schema=schema, table=t, name=col.name, state="absent"
                )
            )
            if col.generated_expr is not None:
                known = known_cols_by_table.get(t, set()) - {col.name}
                for ref_c in expr_referenced_columns(col.generated_expr, known):
                    req.add(
                        OperationDependency(
                            kind="col", schema=schema, table=t, name=ref_c, state="present"
                        )
                    )
                    req.add(
                        OperationDependency(
                            kind="col_type", schema=schema, table=t, name=ref_c, state="present"
                        )
                    )
        case DropColumn(table=t, column=c):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(kind="col_dep", schema=schema, table=t, name=c, state="absent")
            )
            req.add(
                OperationDependency(kind="gen_dep", schema=schema, table=t, name=c, state="absent")
            )
        case AlterColumnType(table=t, column=c):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(kind="gen_dep", schema=schema, table=t, name=c, state="absent")
            )
        case AlterColumnExpression(table=t, column=c):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            known = known_cols_by_table.get(t, set()) - {c}
            for ref_c in expr_referenced_columns(op.new_expr, known):
                req.add(
                    OperationDependency(
                        kind="col", schema=schema, table=t, name=ref_c, state="present"
                    )
                )
                req.add(
                    OperationDependency(
                        kind="col_type", schema=schema, table=t, name=ref_c, state="present"
                    )
                )
        case AddColumnIdentity(table=t, column=c):
            req.add(
                OperationDependency(kind="default", schema=schema, table=t, name=c, state="absent")
            )
        case RestartIdentity(table=t, column=c):
            req.add(
                OperationDependency(
                    kind="identity", schema=schema, table=t, name=c, state="present"
                )
            )
        case AddUnique(table=t, unique=uq):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(
                    kind="constraint", schema=schema, table=t, name=uq.name, state="absent"
                )
            )
            for c in uq.columns:
                req.add(
                    OperationDependency(kind="col", schema=schema, table=t, name=c, state="present")
                )
        case DropConstraint(table=t, name=name, constraint_kind=kind):
            if kind == "pk" or name.endswith("_pkey"):
                req.add(
                    OperationDependency(
                        kind="incoming_fk", schema=schema, table=t, name="", state="absent"
                    )
                )
        case AddPrimaryKey(table=t, name=pk_name, columns=cols):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(OperationDependency(kind="pk", schema=schema, table=t, name="", state="absent"))
            req.add(
                OperationDependency(
                    kind="constraint", schema=schema, table=t, name=pk_name, state="absent"
                )
            )
            for c in cols:
                req.add(
                    OperationDependency(kind="col", schema=schema, table=t, name=c, state="present")
                )
        case AddCheck(table=t, check=chk):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(
                    kind="constraint", schema=schema, table=t, name=chk.name, state="absent"
                )
            )
            for ref_c in expr_referenced_columns(chk.expr_sql, known_cols_by_table.get(t, set())):
                req.add(
                    OperationDependency(
                        kind="col", schema=schema, table=t, name=ref_c, state="present"
                    )
                )
        case AddTemporalConstraint(table=t, temporal=tc):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(
                    kind="constraint", schema=schema, table=t, name=tc.name, state="absent"
                )
            )
            for c in (*tc.columns, tc.range_column):
                req.add(
                    OperationDependency(kind="col", schema=schema, table=t, name=c, state="present")
                )
        case AddForeignKey(table=t, fk=fk):
            rs = fk.ref_schema or schema
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(
                    kind="table", schema=rs, table=fk.ref_table, name="", state="present"
                )
            )
            req.add(
                OperationDependency(
                    kind="constraint", schema=schema, table=t, name=fk.name, state="absent"
                )
            )
            req.add(
                OperationDependency(
                    kind="unique",
                    schema=rs,
                    table=fk.ref_table,
                    name=_cols_key(fk.ref_columns),
                    state="present",
                )
            )
            req.add(
                OperationDependency(
                    kind="pk", schema=rs, table=fk.ref_table, name="", state="absent"
                )
            )
            for c in fk.columns:
                req.add(
                    OperationDependency(kind="col", schema=schema, table=t, name=c, state="present")
                )
            for rc in fk.ref_columns:
                req.add(
                    OperationDependency(
                        kind="col", schema=rs, table=fk.ref_table, name=rc, state="present"
                    )
                )
        case CreateIndex(table=t, index=idx):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(
                    kind="index", schema=schema, table=t, name=idx.name, state="absent"
                )
            )
            for c in idx.columns:
                req.add(
                    OperationDependency(kind="col", schema=schema, table=t, name=c, state="present")
                )
        case SetNotNull(table=t, column=c):
            req.add(
                OperationDependency(kind="table", schema=schema, table=t, name="", state="present")
            )
            req.add(
                OperationDependency(kind="col", schema=schema, table=t, name=c, state="present")
            )
        case _:
            pass
    return frozenset(req)


def _known_columns_by_table(
    ops: Sequence[MigrationOp], current: SchemaSnapshot | None
) -> dict[str, set[str]]:
    cols: dict[str, set[str]] = defaultdict(set)
    if current is not None:
        for tname, tbl in current.tables.items():
            cols[tname].update(c.name for c in tbl.columns)
    for op in ops:
        if isinstance(op, CreateTable):
            cols[op.table.name].update(c.name for c in op.table.columns)
        elif isinstance(op, AddColumn):
            cols[op.table].add(op.column.name)
    return cols


def order_ops_by_dependencies(
    ops: Sequence[MigrationOp],
    *,
    schema: str,
    current: SchemaSnapshot | None = None,
) -> list[MigrationOp]:
    """Deterministically order migration ops via `graphlib.TopologicalSorter` (`DJ1`)."""
    op_list = _defer_cross_op_fks(list(ops), schema=schema)
    known_cols = _known_columns_by_table(op_list, current)
    providers: dict[OperationDependency, list[int]] = defaultdict(list)
    for idx, op in enumerate(op_list):
        for dep in op_provides(op, schema, current=current):
            providers[dep].append(idx)

    ts: TopologicalSorter[int] = TopologicalSorter()
    for idx, op in enumerate(op_list):
        preds: list[int] = []
        for req in op_requires(op, schema, known_cols_by_table=known_cols):
            for prov in providers.get(req, ()):
                if prov != idx:  # pragma: no branch - an op never provides its own prerequisite
                    preds.append(prov)
        ts.add(idx, *preds)

    ts.prepare()
    ordered: list[MigrationOp] = []
    ready_pool: list[int] = []
    while ts.is_active():
        ready_pool.extend(ts.get_ready())
        ready_pool.sort()
        cur_idx = ready_pool.pop(0)
        ordered.append(op_list[cur_idx])
        ts.done(cur_idx)
    return ordered
