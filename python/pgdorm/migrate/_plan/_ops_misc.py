from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import ClassVar, Literal

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, create_extension_ddl
from pgdorm.enums import _require_enum
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    NORM_TO_WIRE_TYPE,
    CompileContext,
    OperationDependency,
    _BaseOp,
    _TableOp,
    dep,
    dep_absent,
    ident_len_hazards,
    parse_seed_pk,
    require_table,
    with_table,
)
from pgdorm.migrate.enums import GrantScope
from pgdorm.model import EXTENSION_SCHEMA, SchemaLintError
from pgdorm.runtime import Transaction


def check_type_table_immutability(
    table: str,
    old_seeds: tuple[tuple[str, str], ...],
    new_seeds: tuple[tuple[str, str], ...],
) -> None:
    old_map = dict(old_seeds)
    for pk_val, new_code in new_seeds:
        old_code = old_map.get(pk_val)
        if old_code is not None and old_code != new_code:
            raise SchemaLintError(
                f"TypeTable {table!r}: cannot update code for existing id={pk_val} "
                f"({old_code!r} -> {new_code!r}); TypeTable (id, code) pairs are immutable — "
                "add a new member and remove the unused old one instead."
            )


def build_sync_type_table_diff(
    tname: str,
    cur_seeds: tuple[tuple[str, str], ...],
    des_seeds: tuple[tuple[str, str], ...],
    pk_info: tuple[str, str] | None,
) -> list[SyncTypeTable]:
    if not des_seeds or des_seeds == cur_seeds:
        return []
    check_type_table_immutability(tname, cur_seeds, des_seeds)
    if pk_info is None:  # pragma: no cover - TypeTable always has a PK
        return []
    pk_col, pk_ty = pk_info
    removed = bool({k for k, _ in cur_seeds} - {k for k, _ in des_seeds})
    return [
        SyncTypeTable(
            table=tname, pk_column=pk_col, pk_pg_type=pk_ty, seeds=des_seeds, prune=removed
        )
    ]


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncTypeTable(_TableOp):
    op_kind: ClassVar[str] = "sync_type_table"
    table: str
    schema: str | None = None
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...]
    prune: bool = False

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        check_type_table_immutability(self.table, tbl.type_seeds, self.seeds)
        return with_table(snapshot, replace(tbl, type_seeds=tuple(sorted(self.seeds))))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff = self.schema or schema
        return frozenset({dep("type_seeds", eff, self.table)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff = self.schema or schema
        return frozenset({dep("table", eff, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        if not self.seeds:
            return ()
        eff_schema = self.schema or ctx.schema
        wire_ty = NORM_TO_WIRE_TYPE.get(self.pk_pg_type, self.pk_pg_type)
        typed_seeds = [(parse_seed_pk(k, self.pk_pg_type), v) for k, v in self.seeds]
        seed_q = RustCompiledQuery.compile_type_table_seed(
            eff_schema, self.table, self.pk_column, wire_ty, typed_seeds
        )
        steps: list[MigrationStep] = [
            MigrationStep(
                action=QueryAction(query=seed_q),
                description=f"Seed new TypeTable rows for {self.table}",
                op_kind=self.op_kind,
                target_table=self.table,
                lock_mode=LockMode.NONE,
            ),
        ]
        if self.prune:
            prune_q = RustCompiledQuery.compile_type_table_prune(
                eff_schema,
                self.table,
                self.pk_column,
                wire_ty,
                [pk_val for pk_val, _ in typed_seeds],
            )
            steps.append(
                MigrationStep(
                    action=QueryAction(query=prune_q),
                    description=f"Prune removed TypeTable rows for {self.table}",
                    op_kind=self.op_kind,
                    target_table=self.table,
                    lock_mode=LockMode.NONE,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True)
class BackfillEnumFkSpec:
    schema: str
    table: str
    fk_col: str
    old_col: str
    type_schema: str
    type_table: str
    type_pk: str


@dataclass(frozen=True, kw_only=True, slots=True)
class BackfillEnumFk(_TableOp):
    """Backfill a new TypeTable FK column from a legacy PG enum column before dropping it."""

    op_kind: ClassVar[str] = "backfill_enum_fk"
    table: str
    fk_col: str
    old_col: str
    type_table: str
    type_pk: str
    schema: str | None = None
    type_schema: str | None = None

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        require_table(snapshot, self.table, self.op_kind)
        return snapshot

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ()

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff = self.schema or schema
        return frozenset(
            {
                dep("backfill", eff, self.table, self.fk_col),
                dep_absent("col_dep", eff, self.table, self.old_col),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff = self.schema or schema
        t_eff = self.type_schema or eff
        return frozenset(
            {
                dep("table", eff, self.table),
                dep("col", eff, self.table, self.fk_col),
                dep("table", t_eff, self.type_table),
                dep("type_seeds", t_eff, self.type_table),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff_schema = self.schema or ctx.schema
        eff_type_schema = self.type_schema or eff_schema
        ddl = RustCompiledDdl.backfill_enum_fk(
            BackfillEnumFkSpec(
                schema=eff_schema,
                table=self.table,
                fk_col=self.fk_col,
                old_col=self.old_col,
                type_schema=eff_type_schema,
                type_table=self.type_table,
                type_pk=self.type_pk,
            )
        )
        return (
            self._step(
                ddl,
                f"Backfill {self.table}.{self.fk_col} from {self.old_col} via {self.type_table}",
                lock=LockMode.NONE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AnalyzeTable(_TableOp):
    op_kind: ClassVar[str] = "analyze_table"
    table: str

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.analyze_table(ctx.schema, self.table)
        return (
            self._step(
                ddl, f"Analyze {self.table}", lock=LockMode.SHARE_UPDATE_EXCLUSIVE, retry=True
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RepackTableDdlSpec:
    schema: str
    table: str
    using_index: str | None = None
    concurrently: bool = True
    analyze: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class RepackTable(_TableOp):
    """PostgreSQL 19+ `REPACK` table compaction (`CONCURRENTLY` by default)."""

    op_kind: ClassVar[str] = "repack_table"
    table: str
    concurrently: bool = True
    using_index: str | None = None
    analyze: bool = True
    schema: str | None = None

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        require_table(snapshot, self.table, self.op_kind, schema=self.schema)
        return snapshot

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if self.concurrently:
            return (
                MigrationHazard(
                    level=HazardLevel.LOCK_SENSITIVE,
                    code="repack_table_concurrently",
                    table=self.table,
                    message=(
                        f"REPACK (CONCURRENTLY) on {self.table!r} requires PostgreSQL 19+, "
                        "logical decoding, a free replication slot, and a brief exclusive swap."
                    ),
                    suggestion=(
                        "Verify `pgdorm doctor` reports REPACK (CONCURRENTLY) ready "
                        "in `server_version` before running."
                    ),
                ),
            )
        return (
            MigrationHazard(
                level=HazardLevel.LOCK_SENSITIVE,
                code="repack_table_exclusive",
                table=self.table,
                message=(
                    f"Non-concurrent REPACK on {self.table!r} holds ACCESS EXCLUSIVE "
                    "for the full table rewrite, blocking all reads and writes."
                ),
                suggestion="Use concurrently=True (the default) for online compaction.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff_schema = self.schema or ctx.schema
        ddl = RustCompiledDdl.repack_table(
            RepackTableDdlSpec(
                schema=eff_schema,
                table=self.table,
                using_index=self.using_index,
                concurrently=self.concurrently,
                analyze=self.analyze,
            )
        )
        mode = " (CONCURRENTLY)" if self.concurrently else ""
        # PG 19 forbids both REPACK (CONCURRENTLY) and REPACK (ANALYZE) inside a TX block.
        return (
            self._step(
                ddl,
                f"Repack{mode} {self.table}",
                lock=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE
                    if self.concurrently
                    else LockMode.ACCESS_EXCLUSIVE
                ),
                hazard=HazardLevel.LOCK_SENSITIVE,
                transactional=not (self.concurrently or self.analyze),
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class EnableRls(_TableOp):
    op_kind: ClassVar[str] = "enable_rls"
    table: str
    force: bool = True

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        steps = [
            self._step(
                RustCompiledDdl.enable_rls(ctx.schema, self.table, force=False),
                f"Enable RLS on {self.table}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            )
        ]
        if self.force:
            steps.append(
                self._step(
                    RustCompiledDdl.enable_rls(ctx.schema, self.table, force=True),
                    f"Force RLS on {self.table}",
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicy(_TableOp):
    op_kind: ClassVar[str] = "create_policy"
    table: str
    name: str
    using_sql: str
    with_check_sql: str | None = None

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.name, self.table)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.create_policy(
            ctx.schema, self.table, self.name, self.using_sql, with_check_sql=self.with_check_sql
        )
        desc = f"Create RLS policy {self.name} on {self.table}"
        return (self._step(ddl, desc, hazard=HazardLevel.LOCK_SENSITIVE, retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSchema(_BaseOp):
    op_kind: ClassVar[str] = "grant_schema"
    schema: str
    role: str
    scope: GrantScope = GrantScope.SCHEMA_USAGE

    def __post_init__(self) -> None:
        _require_enum(self.scope, GrantScope, param="scope")

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.grant_schema(self.schema, self.role, self.scope)
        desc = f"Grant {self.scope} on {self.schema} to {self.role}"
        return (self._step(ddl, desc, lock=LockMode.NONE),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropSequence(_BaseOp):
    op_kind: ClassVar[str] = "drop_sequence"
    name: str
    seq_schema: str | None = None
    table: str | None = None
    column: str | None = None
    if_exists: bool = True

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:  # pragma: no cover - exercised by live PG serial tests
        if self.table is not None and self.column is not None:
            return frozenset({dep_absent("default", schema, self.table, self.column)})
        return frozenset()

    def compile_steps(
        self, ctx: CompileContext
    ) -> tuple[MigrationStep, ...]:  # pragma: no cover - exercised by live PG serial tests
        target_schema = self.seq_schema or ctx.schema
        ddl = RustCompiledDdl.drop_sequence(target_schema, self.name, self.if_exists)
        return (self._step(ddl, f"Drop sequence {target_schema}.{self.name}", retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class SetTablePersistence(_BaseOp):
    op_kind: ClassVar[str] = "set_table_persistence"
    table: str
    unlogged: bool

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        return with_table(snapshot, replace(tbl, unlogged=self.unlogged))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if is_new_table:
            return ()
        mode = "UNLOGGED" if self.unlogged else "LOGGED"
        return (
            MigrationHazard(
                level=HazardLevel.LOCK_SENSITIVE,
                code="table_persistence_rewrite",
                table=self.table,
                message=(
                    f"Changing table persistence to {mode} rewrites the table under "
                    "ACCESS EXCLUSIVE lock."
                ),
            ),
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("table", schema, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.set_table_persistence(ctx.schema, self.table, self.unlogged)
        mode = "UNLOGGED" if self.unlogged else "LOGGED"
        return (
            self._step(
                ddl,
                f"Set table {self.table} to {mode}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.LOCK_SENSITIVE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetComment(_BaseOp):
    op_kind: ClassVar[str] = "set_comment"
    kind: Literal["schema", "table", "column", "view", "materialized_view"]
    table: str | None = None
    column: str | None = None
    comment: str | None = None

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        if self.kind == "schema" or self.table is None:
            return replace(snapshot, schema_comment=self.comment)
        tbl = require_table(snapshot, self.table, self.op_kind)
        if self.kind == "table":
            return with_table(snapshot, replace(tbl, comment=self.comment))
        new_cols = tuple(
            replace(c, comment=self.comment) if c.name == self.column else c for c in tbl.columns
        )
        return with_table(snapshot, replace(tbl, columns=new_cols))

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        if self.kind == "table" and self.table:
            return frozenset({dep("table", schema, self.table)})
        if self.kind == "column" and self.table and self.column:
            return frozenset(
                {dep("table", schema, self.table), dep("col", schema, self.table, self.column)}
            )
        return frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff_schema = ctx.schema
        eff_table = self.table
        if eff_table and "." in eff_table:  # pragma: no cover - schema-qualified table name
            eff_schema, eff_table = eff_table.split(".", 1)
        ddl = RustCompiledDdl.set_comment(
            self.kind, eff_schema, eff_table, self.column, self.comment
        )
        target = self.table or ctx.schema
        if self.column:
            target = f"{target}.{self.column}"
        action = "Set" if self.comment is not None else "Clear"
        return (self._step(ddl, f"{action} comment on {self.kind} {target}"),)


@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython(_BaseOp):
    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: Callable[[Transaction], Awaitable[None]]
    target_table: str | None = None

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        return (
            MigrationStep(
                action=PythonAction(name=self.name, fn=self.fn),
                description=f"Run Python migration {self.name}",
                op_kind=self.op_kind,
                target_table=self.target_table,
                separate_tx=True,
                lock_mode=LockMode.NONE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateExtension(_BaseOp):
    """Install a database-wide extension the schema needs; never dropped by pgdorm."""

    op_kind: ClassVar[str] = "create_extension"
    name: str
    schema: str = EXTENSION_SCHEMA

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return replace(snapshot, extensions=tuple(sorted({*snapshot.extensions, self.name})))

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = create_extension_ddl(self.name, self.schema)
        return (self._step(ddl, f"Create extension {self.name}", lock=LockMode.NONE),)


def extension_ops(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[CreateExtension]:
    # Create-only: extensions are shared by every schema in the database, so missing ones are
    # added and extra ones (plpgsql, ...) are left alone instead of being reported or dropped.
    return [CreateExtension(name=n) for n in desired.extensions if n not in current.extensions]
