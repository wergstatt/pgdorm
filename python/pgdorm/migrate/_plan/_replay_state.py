"""Mutable replay catalog state and schema/table/column mutators."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Protocol, assert_never

from pgdorm.enums import Privilege
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    ExcludeSnapshot,
    IndexSnapshot,
    MigrationError,
    TableSnapshot,
    normalize_pg_type,
)
from pgdorm.migrate._plan._op_base import expr_referenced_columns, split_table
from pgdorm.migrate._plan._ops import (
    AddColumn,
    AlterColumnExpression,
    AlterColumnType,
    DropColumn,
    DropColumnDefault,
    DropNotNull,
    DropTable,
    RenameColumn,
    RenameTable,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate.enums import GrantTargetKind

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


class NamedItem(Protocol):
    @property
    def name(self) -> str: ...


def upsert_named[T: NamedItem](items: tuple[T, ...], new_item: T) -> tuple[T, ...]:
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


def _index_uses_col(ix: IndexSnapshot, col_name: str, known_cols: set[str]) -> bool:
    if col_name in ix.columns or col_name in ix.include:
        return True
    if ix.where_sql is not None and col_name in expr_referenced_columns(ix.where_sql, known_cols):
        return True
    return any(
        e is not None and col_name in expr_referenced_columns(e, known_cols) for e in ix.exprs
    )


def _exclude_uses_col(ex: ExcludeSnapshot, col_name: str, known_cols: set[str]) -> bool:
    return any(c == col_name for c, _ in ex.elements) or (
        ex.where_sql is not None and col_name in expr_referenced_columns(ex.where_sql, known_cols)
    )


def _drop_column(state: ReplayState, op: DropColumn) -> None:
    eff, bare = split_table(op._table_str(), state.default_schema)
    col_name = op._col_str()
    tbl = state.require_table(eff, bare, op_kind=op.op_kind)
    known_cols = {c.name for c in tbl.columns}
    state.tables[(eff, bare)] = replace(
        tbl,
        columns=tuple(c for c in tbl.columns if c.name != col_name),
        primary_key_columns=tuple(c for c in tbl.primary_key_columns if c != col_name),
        unique_constraints=tuple(u for u in tbl.unique_constraints if col_name not in u.columns),
        foreign_keys=tuple(fk for fk in tbl.foreign_keys if col_name not in fk.columns),
        checks=tuple(
            ck
            for ck in tbl.checks
            if col_name not in expr_referenced_columns(ck.expr_sql, known_cols)
        ),
        temporal_constraints=tuple(
            tc
            for tc in tbl.temporal_constraints
            if col_name not in tc.columns and tc.range_column != col_name
        ),
        excludes=tuple(
            ex for ex in tbl.excludes if not _exclude_uses_col(ex, col_name, known_cols)
        ),
        indexes=tuple(ix for ix in tbl.indexes if not _index_uses_col(ix, col_name, known_cols)),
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
        case _ as unreachable:  # pragma: no cover - exhaustive ColumnOp union
            assert_never(unreachable)
    state.update_col(eff, bare, op._col_str(), op_kind=op.op_kind, updates=updates)
