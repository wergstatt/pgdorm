from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    HazardLevel,
    IndexSnapshot,
    IrreversibleMigrationError,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _TableOp,
    dep,
    dep_absent,
    ident_len_hazards,
    index_ddl_spec,
    require_table,
    resolve_table_key,
    split_table,
    with_table,
)
from pgdorm.migrate._plan._serde import (
    req_bool,
    req_mapping,
    req_str,
    require_before_table,
)
from pgdorm.model import JsonValue


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndex(_TableOp):
    op_kind: ClassVar[str] = "create_index"
    table: str
    index: IndexSnapshot
    partitioned: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreateIndex:
        return cls(
            table=req_str(data, "table"),
            index=IndexSnapshot.from_dict(req_mapping(data, "index")),
            partitioned=req_bool(data, "partitioned", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        idxs = tuple(sorted((*tbl.indexes, replace(self.index, valid=True)), key=lambda i: i.name))
        return with_table(snapshot, replace(tbl, indexes=idxs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.index.name, self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("index", eff, bare, self.index.name),
                *(
                    dep("col", eff, bare, c)
                    for i, c in enumerate(self.index.columns)
                    if i >= len(self.index.exprs) or self.index.exprs[i] is None
                ),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        use_concurrent = ctx.online and not ctx.is_new_table and not self.partitioned
        ddl = RustCompiledDdl.create_index(
            index_ddl_spec(eff, bare, self.index, concurrently=use_concurrent)
        )
        return (
            self._step(
                ddl,
                f"Create index {self.index.name} on {bare}",
                transactional=not use_concurrent,
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.SHARE,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[DropIndex]:
        del before
        return (DropIndex(table=self.table, name=self.index.name, partitioned=self.partitioned),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropIndex(_TableOp):
    op_kind: ClassVar[str] = "drop_index"
    table: str
    name: str
    partitioned: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropIndex:
        return cls(
            table=req_str(data, "table"),
            name=req_str(data, "name"),
            partitioned=req_bool(data, "partitioned", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        new_idxs = tuple(i for i in tbl.indexes if i.name != self.name)
        if len(new_idxs) == len(tbl.indexes):
            raise MigrationError(
                f"Cannot apply drop_index: index {self.name!r} not found on {self.table!r}"
            )
        return with_table(snapshot, replace(tbl, indexes=new_idxs))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        out = {dep_absent("index", eff, bare, self.name)}
        if current is not None and (
            tbl := current.tables.get(resolve_table_key(current, self.table))
        ):
            for idx in tbl.indexes:
                if idx.name == self.name:
                    out.update(dep_absent("col_dep", eff, bare, c) for c in idx.columns)
        return frozenset(out)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, _ = split_table(self.table, ctx.schema)
        use_concurrent = ctx.online and not self.partitioned
        ddl = RustCompiledDdl.drop_index(eff, self.name, concurrently=use_concurrent)
        return (
            self._step(
                ddl,
                f"Drop index {self.name}",
                transactional=not use_concurrent,
                lock=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.ACCESS_EXCLUSIVE
                ),
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=not use_concurrent,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateIndex]:
        tbl = require_before_table(before, self.table, self.op_kind)
        idx = next((i for i in tbl.indexes if i.name == self.name), None)
        if idx is None:
            raise IrreversibleMigrationError(
                f"Cannot reverse 'drop_index': index {self.name!r} not found on {self.table!r}."
            )
        return (
            CreateIndex(
                table=self.table,
                index=idx,
                partitioned=self.partitioned or (tbl.partition_by is not None),
            ),
        )
