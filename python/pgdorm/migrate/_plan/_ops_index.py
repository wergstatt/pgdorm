"""Index migration operations (`CreateIndex`, `DropIndex`, `RenameIndex`)."""

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import ClassVar, Protocol, runtime_checkable

from pgdorm.migrate._catalog import (
    DdlAction,
    IndexSnapshot,
    MigrationHazard,
    MigrationStep,
    PartitionedIndexTarget,
)
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    TableRef,
    _TableOp,
    check_ident_length,
    ddl_obj,
    dep,
    extract_referenced_cols,
    index_ddl_spec,
    lookup_table_snapshot,
    resolve_col_ref,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate._plan._ops_con_coerce import format_create_index_sql
from pgdorm.migrate.enums import DependencyState, HazardLevel, IndexOrder, LockMode, UniqueNulls
from pgdorm.model import ColBase, ExprBase, Index, IndexAccessMethod
from pgdorm.query._internal import CompiledDdl


@runtime_checkable
class _IndexColLike(Protocol):
    target: ColBase | ExprBase
    order: IndexOrder
    opclass: str | None


def _unpack_index_item(item: object) -> tuple[object, IndexOrder, str | None]:
    if isinstance(item, _IndexColLike):
        return item.target, item.order, item.opclass
    return item, IndexOrder.ASC, None


def _coerce_index_item(table: str, item: object) -> tuple[str, IndexOrder, str | None, str | None]:
    target, order, opclass = _unpack_index_item(item)
    if isinstance(target, (str, ColBase)):
        return resolve_col_ref(target, table_ref=table), order, opclass, None
    if isinstance(target, ExprBase):
        expr_sql = target.to_ddl_sql()
        slug = f"expr_{hashlib.sha256(expr_sql.encode()).hexdigest()[:8]}"
        return slug, order, opclass, expr_sql
    raise TypeError(f"Unsupported index key expression: {type(target).__name__}")


def _coerce_index(table: str, raw: object, name: str | None) -> IndexSnapshot:
    if isinstance(raw, IndexSnapshot):
        return replace(raw, name=name) if name else raw
    if not isinstance(raw, Index):
        raise TypeError(f"Expected IndexSnapshot or pg.Index, got {type(raw).__name__}")
    unpacked = [_coerce_index_item(table, item) for item in raw.col_refs]
    cols = tuple(c for c, _, _, _ in unpacked)
    orders = tuple(o for _, o, _, _ in unpacked)
    opclasses = tuple(opc for _, _, opc, _ in unpacked)
    exprs = tuple(ex for _, _, _, ex in unpacked)
    bare = table.split(".", 1)[-1]
    ix_name = name or raw.name or f"ix__{bare}__{'_'.join(cols)}"[:63]
    nnd = raw.nulls is UniqueNulls.NOT_DISTINCT
    inc = tuple(resolve_col_ref(c, table_ref=table) for c in raw.include_refs)
    using = raw.using.name if isinstance(raw.using, IndexAccessMethod) else raw.using.value
    return IndexSnapshot(
        name=ix_name,
        columns=cols,
        unique=raw.unique,
        using=using,
        where_sql=raw.where_sql,
        valid=True,
        nulls_not_distinct=nnd,
        column_orders=orders if any(o is not IndexOrder.ASC for o in orders) else (),
        opclasses=opclasses if any(o is not None for o in opclasses) else (),
        exprs=exprs if any(e is not None for e in exprs) else (),
        include=inc,
        storage_params=raw.storage_params,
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
class CreateIndex(_TableOp):
    """Create a PostgreSQL index (CONCURRENTLY when online on an existing unpartitioned table)."""

    op_kind: ClassVar[str] = "create_index"
    index: IndexSnapshot
    name: str | None = field(default=None, metadata={"omit_default": True})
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
        return check_ident_length(self.index.name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("index", ctx.schema, ctx.table, self.index.name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        cols = _index_referenced_cols(self.index, ctx.known_cols())
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", ctx.schema, ctx.table),
                dep("index", ctx.schema, ctx.table, self.index.name, DependencyState.ABSENT),
                *(dep("col", ctx.schema, ctx.table, c) for c in cols),
                *(dep("col_type", ctx.schema, ctx.table, c) for c in cols),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        concurrent = ctx.online and not ctx.is_new_table and not self.partitioned
        only_parent = ctx.online and not ctx.is_new_table and self.partitioned
        spec = index_ddl_spec(
            ctx.schema,
            ctx.table,
            self.index,
            concurrently=concurrent,
            if_not_exists=True,
            only=only_parent,
        )
        action = DdlAction(
            ddl=ddl_obj(format_create_index_sql(spec)),
            concurrent_index=(ctx.schema, self.index.name) if concurrent else None,
            partitioned_index=(
                PartitionedIndexTarget(schema=ctx.schema, table=ctx.table, index=self.index)
                if only_parent
                else None
            ),
        )
        yield ctx.step(
            action,
            f"Create index {self.index.name} on {ctx.table}",
            lock_mode=(
                LockMode.SHARE_UPDATE_EXCLUSIVE if (concurrent or only_parent) else LockMode.SHARE
            ),
            hazard_level=(
                HazardLevel.LOCK_SENSITIVE
                if (self.partitioned and not ctx.online and not ctx.is_new_table)
                else HazardLevel.SAFE
            ),
            transactional=not (concurrent or only_parent),
            retry_on_lock_timeout=not (concurrent or only_parent or ctx.is_new_table),
            idempotent_if_exists=True,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropIndex(_TableOp):
    """Drop an existing index (`DROP INDEX [CONCURRENTLY] IF EXISTS`)."""

    op_kind: ClassVar[str] = "drop_index"
    name: str
    partitioned: bool = False

    def __init__(self, *, table: TableRef, name: str, partitioned: bool = False) -> None:
        set_fields(self, table=resolve_table_ref(table), name=name, partitioned=partitioned)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.LOCK_SENSITIVE,
                code="drop_index",
                message=f"Dropping index '{self.name}' on '{self.table}' may regress query plans",
                table=self.table,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("index", ctx.schema, ctx.table, self.name, DependencyState.ABSENT)}
        tbl = lookup_table_snapshot(ctx.current, ctx.schema, ctx.table)
        if tbl is not None:
            known = {c.name for c in tbl.columns}
            for ix in tbl.indexes:
                if ix.name == self.name:
                    for col_name in _index_referenced_cols(ix, known):
                        deps.add(
                            dep("col_dep", ctx.schema, ctx.table, col_name, DependencyState.ABSENT)
                        )
        return frozenset(deps)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        concurrent = ctx.online and not ctx.is_new_table and not self.partitioned
        ddl = CompiledDdl.drop_index(ctx.schema, self.name, concurrently=concurrent, if_exists=True)
        yield ctx.step(
            ddl,
            f"Drop index {self.name} on {ctx.table}",
            lock_mode=(
                LockMode.SHARE_UPDATE_EXCLUSIVE if concurrent else LockMode.ACCESS_EXCLUSIVE
            ),
            hazard_level=HazardLevel.LOCK_SENSITIVE,
            transactional=not concurrent,
            retry_on_lock_timeout=not concurrent,
            idempotent_if_exists=True,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameIndex(_TableOp):
    """Rename an index (`ALTER INDEX ... RENAME TO ...`)."""

    op_kind: ClassVar[str] = "rename_index"
    old_name: str
    new_name: str

    def __init__(self, *, table: TableRef, old_name: str, new_name: str) -> None:
        set_fields(self, table=resolve_table_ref(table), old_name=old_name, new_name=new_name)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.new_name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("index", ctx.schema, ctx.table, self.old_name, DependencyState.ABSENT),
                dep("index", ctx.schema, ctx.table, self.new_name),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.rename_index(ctx.schema, self.old_name, self.new_name),
            f"Rename index {self.old_name} to {self.new_name} on {ctx.table}",
            hazard_level=HazardLevel.LOCK_SENSITIVE,
        )
