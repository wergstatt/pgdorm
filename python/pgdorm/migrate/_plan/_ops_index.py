"""Index, partition, maintenance (REINDEX/REPACK/ANALYZE), and comment migration operations."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm.migrate._catalog import (
    DdlAction,
    IndexSnapshot,
    MigrationHazard,
    MigrationStep,
    PartitionedIndexTarget,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    TableRef,
    check_ident_length,
    ddl_obj,
    dep,
    extract_referenced_cols,
    index_ddl_spec,
    known_cols_for,
    lookup_table_snapshot,
    resolve_col_ref,
    resolve_op_target,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate._plan._ops_constraints import _format_create_index_sql
from pgdorm.migrate.enums import DependencyState, HazardLevel, IndexOrder, LockMode, UniqueNulls
from pgdorm.model import Index
from pgdorm.query._internal import CompiledDdl


def _format_storage_val(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if s.startswith("'") and s.endswith("'"):
        return s
    return "'" + s.replace("'", "''") + "'"


def _order_from_direction(item: object) -> IndexOrder:
    direction = str(getattr(item, "direction", "asc")).lower()
    if direction == "desc":
        return (
            IndexOrder.DESC_NULLS_LAST
            if bool(getattr(item, "nulls_last", False))
            else IndexOrder.DESC
        )
    return (
        IndexOrder.ASC_NULLS_FIRST if bool(getattr(item, "nulls_first", False)) else IndexOrder.ASC
    )


def _unpack_index_item(item: object) -> tuple[object, IndexOrder, str | None]:
    if hasattr(item, "target") and hasattr(item, "order"):
        raw_order = getattr(item, "order", IndexOrder.ASC)
        order = raw_order if isinstance(raw_order, IndexOrder) else IndexOrder.ASC
        raw_opc = getattr(item, "opclass", None)
        return getattr(item, "target", item), order, str(raw_opc) if raw_opc is not None else None
    if hasattr(item, "expr") and hasattr(item, "direction"):
        raw_opc = getattr(item, "opclass", None)
        return (
            getattr(item, "expr", item),
            _order_from_direction(item),
            str(raw_opc) if raw_opc is not None else None,
        )
    return item, IndexOrder.ASC, None


def _coerce_index_item(table: str, item: object) -> tuple[str, IndexOrder, str | None, str | None]:
    target, order, opclass = _unpack_index_item(item)
    if isinstance(target, str) or (
        hasattr(target, "name") and (hasattr(target, "table") or hasattr(target, "owner"))
    ):
        return resolve_col_ref(target, table_ref=table), order, opclass, None
    to_ddl = getattr(target, "to_ddl_sql", None)
    if not callable(to_ddl):
        raise TypeError(f"Unsupported index key expression: {type(target).__name__}")
    expr_sql = str(to_ddl())
    slug = f"expr_{hashlib.sha256(expr_sql.encode()).hexdigest()[:8]}"
    return slug, order, opclass, expr_sql


def _coerce_storage_params(raw: object) -> tuple[tuple[str, str], ...]:
    with_raw = getattr(raw, "storage_params", None) or getattr(raw, "with_", None) or ()
    if isinstance(with_raw, Mapping):
        return tuple((str(k), _format_storage_val(v)) for k, v in with_raw.items())
    if isinstance(with_raw, Sequence):
        return tuple((str(k), str(v)) for k, v in with_raw)
    return ()


def _coerce_index_where(raw: object) -> str | None:
    where_sql = getattr(raw, "where_sql", None)
    if where_sql is not None:
        return str(where_sql)
    where_obj = getattr(raw, "where", None)
    to_ddl = getattr(where_obj, "to_ddl_sql", None) if where_obj is not None else None
    return str(to_ddl()) if callable(to_ddl) else None


def _coerce_index_using(raw: object) -> str:
    using_raw = getattr(raw, "using", "btree")
    if hasattr(using_raw, "name") and type(using_raw).__name__ == "IndexAccessMethod":
        return str(getattr(using_raw, "name", using_raw))
    return str(getattr(using_raw, "value", using_raw))


def _coerce_index(table: str, raw: object, name: str | None) -> IndexSnapshot:
    if isinstance(raw, IndexSnapshot):
        return replace(raw, name=name) if name else raw
    is_decl = type(raw).__name__ == "Index"
    raw_items = getattr(raw, "col_refs", None) if is_decl else None
    if raw_items is None and is_decl:
        raw_items = getattr(raw, "keys", None)
    if raw_items is None:
        raise TypeError(f"Expected IndexSnapshot or pg.Index, got {type(raw).__name__}")
    unpacked = [_coerce_index_item(table, item) for item in raw_items]
    cols = tuple(c for c, _, _, _ in unpacked)
    orders = tuple(o for _, o, _, _ in unpacked)
    opclasses = tuple(opc for _, _, opc, _ in unpacked)
    exprs = tuple(ex for _, _, _, ex in unpacked)
    bare = table.split(".", 1)[-1]
    raw_name = getattr(raw, "name", None)
    ix_name = name or (str(raw_name) if raw_name else None) or f"ix__{bare}__{'_'.join(cols)}"[:63]
    unique_raw = getattr(raw, "unique", False)
    nulls_raw = getattr(raw, "nulls", None)
    nnd = unique_raw is UniqueNulls.NOT_DISTINCT or nulls_raw is UniqueNulls.NOT_DISTINCT
    raw_inc = getattr(raw, "include_refs", None)
    inc_seq = getattr(raw, "include", ()) if raw_inc is None else raw_inc
    inc = tuple(resolve_col_ref(c, table_ref=table) for c in inc_seq)
    return IndexSnapshot(
        name=ix_name,
        columns=cols,
        unique=bool(unique_raw),
        using=_coerce_index_using(raw),
        where_sql=_coerce_index_where(raw),
        valid=True,
        nulls_not_distinct=nnd,
        column_orders=orders if any(o is not IndexOrder.ASC for o in orders) else (),
        opclasses=opclasses if any(o is not None for o in opclasses) else (),
        exprs=exprs if any(e is not None for e in exprs) else (),
        include=inc,
        storage_params=_coerce_storage_params(raw),
    )


def _index_referenced_cols(ix: IndexSnapshot, known_cols: set[str]) -> set[str]:
    cols: set[str] = set()
    for i, c in enumerate(ix.columns):
        has_expr = i < len(ix.exprs) and ix.exprs[i] is not None
        if not has_expr and not c.startswith("expr_"):
            cols.add(c)
    cols.update(ix.include)
    for ex in ix.exprs:
        if ex:
            cols.update(extract_referenced_cols(ex, known_cols))
    if ix.where_sql:
        cols.update(extract_referenced_cols(ix.where_sql, known_cols))
    return cols


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreateIndex:
    """Create a PostgreSQL index (CONCURRENTLY when online on an existing unpartitioned table)."""

    op_kind: ClassVar[str] = "create_index"
    table: str
    index: IndexSnapshot
    name: str | None = None
    partitioned: bool = False

    def __init__(
        self,
        *,
        table: TableRef,
        index: IndexSnapshot | Index,
        name: str | None = None,
        partitioned: bool = False,
    ) -> None:
        tbl = resolve_table_ref(table)
        set_fields(
            self,
            table=tbl,
            index=_coerce_index(tbl, index, name),
            name=None,
            partitioned=partitioned,
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.index.name, table=self.table)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset({dep("index", sch, bare, self.index.name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema)
        kcols = known_cols_for(known_cols_by_table, sch, bare)
        cols = _index_referenced_cols(self.index, kcols)
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", sch, bare),
                dep("index", sch, bare, self.index.name, DependencyState.ABSENT),
                *(dep("col", sch, bare, c) for c in cols),
            }
        )

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        concurrent = online and not is_new_table and not self.partitioned
        only_parent = online and not is_new_table and self.partitioned
        spec = index_ddl_spec(
            sch,
            bare,
            self.index,
            concurrently=concurrent,
            if_not_exists=True,
            only=only_parent,
        )
        sql = _format_create_index_sql(spec)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Create index {self.index.name} on {bare}",
                action=DdlAction(
                    ddl=ddl_obj(sql),
                    concurrent_index=(sch, self.index.name) if concurrent else None,
                    partitioned_index=(
                        PartitionedIndexTarget(schema=sch, table=bare, index=self.index)
                        if only_parent
                        else None
                    ),
                ),
                lock_mode=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE
                    if (concurrent or only_parent)
                    else LockMode.SHARE
                ),
                hazard_level=(
                    HazardLevel.LOCK_SENSITIVE
                    if (self.partitioned and not online and not is_new_table)
                    else HazardLevel.SAFE
                ),
                transactional=not (concurrent or only_parent),
                retry_on_lock_timeout=not (concurrent or only_parent or is_new_table),
                idempotent_if_exists=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropIndex:
    """Drop an existing index (`DROP INDEX [CONCURRENTLY] IF EXISTS`)."""

    op_kind: ClassVar[str] = "drop_index"
    table: str
    name: str
    partitioned: bool = False

    def __init__(self, *, table: TableRef, name: str, partitioned: bool = False) -> None:
        set_fields(self, table=resolve_table_ref(table), name=name, partitioned=partitioned)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.LOCK_SENSITIVE,
                code="drop_index",
                message=f"Dropping index '{self.name}' on '{self.table}' may regress query plans",
                table=self.table,
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        deps = {dep("index", sch, bare, self.name, DependencyState.ABSENT)}
        tbl = lookup_table_snapshot(current, sch, bare)
        if tbl is not None:
            known = {c.name for c in tbl.columns}
            for ix in tbl.indexes:
                if ix.name == self.name:
                    for col_name in _index_referenced_cols(ix, known):
                        deps.add(dep("col_dep", sch, bare, col_name, DependencyState.ABSENT))
        return frozenset(deps)

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset()

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        concurrent = online and not is_new_table and not self.partitioned
        ddl = CompiledDdl.drop_index(sch, self.name, concurrently=concurrent, if_exists=True)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop index {self.name} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE if concurrent else LockMode.ACCESS_EXCLUSIVE
                ),
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                transactional=not concurrent,
                retry_on_lock_timeout=not concurrent,
                idempotent_if_exists=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameIndex:
    """Rename an index (`ALTER INDEX ... RENAME TO ...`)."""

    op_kind: ClassVar[str] = "rename_index"
    table: str
    old_name: str
    new_name: str

    def __init__(self, *, table: TableRef, old_name: str, new_name: str) -> None:
        set_fields(self, table=resolve_table_ref(table), old_name=old_name, new_name=new_name)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.new_name, table=self.table)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset(
            {
                dep("index", sch, bare, self.old_name, DependencyState.ABSENT),
                dep("index", sch, bare, self.new_name),
            }
        )

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset({dep("table", sch, bare)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        ddl = CompiledDdl.rename_index(sch, self.old_name, self.new_name)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Rename index {self.old_name} to {self.new_name} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )
