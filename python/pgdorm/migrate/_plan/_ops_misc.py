from dataclasses import InitVar, dataclass, field
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, create_extension_ddl
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    PythonAction,
    PythonMigrationFn,
    QueryAction,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    NORM_TO_WIRE_TYPE,
    CompileContext,
    OperationDependency,
    TableRef,
    _BaseOp,
    _TableOp,
    _TypedTableOp,
    compile_policy_expr,
    dep,
    hazard,
    ident_len_hazards,
    parse_seed_pk,
    split_table,
)
from pgdorm.model import EXTENSION_SCHEMA, Expr, SchemaLintError


def check_type_table_immutability(
    table: str,
    old_seeds: tuple[tuple[str, str], ...],
    new_seeds: tuple[tuple[str, str], ...],
) -> None:
    old_map = dict(old_seeds)
    for pk_val, new_code in new_seeds:
        if (old_code := old_map.get(pk_val)) is not None and old_code != new_code:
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
    removed = bool({k for k, _ in cur_seeds} - {k for k, _ in des_seeds})
    return [
        SyncTypeTable(
            table=tname, pk_column=pk_info[0], pk_pg_type=pk_info[1], seeds=des_seeds, prune=removed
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

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if not self.prune:
            return ()
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "prune_type_table_rows",
                self.table,
                f"Pruning removed rows from TypeTable {self.table!r} permanently deletes data.",
                "Pass allow_destructive=True after verifying no rows reference pruned members.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        return frozenset({dep("type_seeds", eff, bare)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        if not self.seeds:
            return ()
        eff, bare = split_table(self.table, ctx.schema, self.schema)
        wire_ty = NORM_TO_WIRE_TYPE.get(self.pk_pg_type, self.pk_pg_type)
        typed_seeds = [(parse_seed_pk(k, self.pk_pg_type), v) for k, v in self.seeds]
        seed_q = RustCompiledQuery.compile_type_table_seed(
            eff, bare, self.pk_column, wire_ty, typed_seeds
        )
        steps = [
            MigrationStep(
                action=QueryAction(query=seed_q),
                description=f"Seed new TypeTable rows for {bare}",
                op_kind=self.op_kind,
                target_table=self.table,
                lock_mode=LockMode.NONE,
            ),
        ]
        if self.prune:
            prune_q = RustCompiledQuery.compile_type_table_prune(
                eff, bare, self.pk_column, wire_ty, [pk_val for pk_val, _ in typed_seeds]
            )
            steps.append(
                MigrationStep(
                    action=QueryAction(query=prune_q),
                    description=f"Prune removed TypeTable rows for {bare}",
                    op_kind=self.op_kind,
                    target_table=self.table,
                    lock_mode=LockMode.NONE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True)
class AnalyzeTable(_TableOp):
    op_kind: ClassVar[str] = "analyze_table"
    table: str

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.analyze_table(eff, bare)
        return (
            self._step(ddl, f"Analyze {bare}", lock=LockMode.SHARE_UPDATE_EXCLUSIVE, retry=True),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class EnableRls(_TypedTableOp):
    op_kind: ClassVar[str] = "enable_rls"
    table: TableRef
    force: bool = True

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        steps = [
            self._step(
                RustCompiledDdl.enable_rls(eff, bare, force=False),
                f"Enable RLS on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            )
        ]
        if self.force:
            steps.append(
                self._step(
                    RustCompiledDdl.enable_rls(eff, bare, force=True),
                    f"Force RLS on {bare}",
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForceRls(_TypedTableOp):
    op_kind: ClassVar[str] = "force_rls"
    table: TableRef
    force: bool = True

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if self.force:
            return ()
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.BREAKING,
                "no_force_rls",
                tname,
                f"Removing FORCE ROW LEVEL SECURITY on {tname!r} lets table owners bypass RLS.",
                "Verify tenant isolation or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        if self.force:
            return (
                self._step(
                    RustCompiledDdl.enable_rls(eff, bare, force=True),
                    f"Force RLS on {bare}",
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                ),
            )
        return (
            self._step(
                RustCompiledDdl.disable_rls(eff, bare, no_force=True),
                f"Remove FORCE RLS on {bare}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DisableRls(_TypedTableOp):
    op_kind: ClassVar[str] = "disable_rls"
    table: TableRef
    disable: bool = True
    no_force: bool = True

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.BREAKING,
                "disable_rls",
                tname,
                f"Disabling row-level security on {tname!r} exposes previously filtered rows.",
                "Verify tenant isolation or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        steps: list[MigrationStep] = []
        if self.no_force:
            steps.append(
                self._step(
                    RustCompiledDdl.disable_rls(eff, bare, no_force=True),
                    f"Remove FORCE RLS on {bare}",
                    hazard=HazardLevel.BREAKING,
                    retry=True,
                )
            )
        if self.disable:
            steps.append(
                self._step(
                    RustCompiledDdl.disable_rls(eff, bare, no_force=False),
                    f"Disable RLS on {bare}",
                    hazard=HazardLevel.BREAKING,
                    retry=True,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicyDdlSpec:
    schema: str
    table: str
    name: str
    using_sql: str | None = None
    with_check_sql: str | None = None
    cmd: str = "ALL"
    permissive: bool = True
    roles: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicy(_TypedTableOp):
    op_kind: ClassVar[str] = "create_policy"
    table: TableRef
    name: str
    using: InitVar[Expr[bool] | None] = None
    with_check: InitVar[Expr[bool] | None] = None
    cmd: str = "ALL"
    permissive: bool = True
    roles: tuple[str, ...] = ()
    using_sql: str | None = field(init=False)
    with_check_sql: str | None = field(init=False)

    def __post_init__(self, using: Expr[bool] | None, with_check: Expr[bool] | None) -> None:
        super().__post_init__()
        object.__setattr__(self, "using_sql", compile_policy_expr(using, label="using"))
        object.__setattr__(
            self, "with_check_sql", compile_policy_expr(with_check, label="with_check")
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.name, self._table_str())

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.create_policy(
            CreatePolicyDdlSpec(
                schema=eff,
                table=bare,
                name=self.name,
                using_sql=self.using_sql,
                with_check_sql=self.with_check_sql,
                cmd=self.cmd,
                permissive=self.permissive,
                roles=self.roles,
            )
        )
        return (
            self._step(
                ddl,
                f"Create RLS policy {self.name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropPolicy(_TypedTableOp):
    op_kind: ClassVar[str] = "drop_policy"
    table: TableRef
    name: str
    if_exists: bool = True

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.BREAKING,
                "drop_policy",
                tname,
                f"Dropping RLS policy {self.name!r} on {tname!r} changes row visibility.",
                "Verify tenant isolation or pass allow_breaking=True.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.drop_policy(eff, bare, self.name, if_exists=self.if_exists)
        return (
            self._step(
                ddl,
                f"Drop RLS policy {self.name} on {bare}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython(_BaseOp):
    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: PythonMigrationFn
    target_table: str | None = None
    atomic: bool = True

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        return (
            MigrationStep(
                action=PythonAction(name=self.name, fn=self.fn, atomic=self.atomic),
                description=f"Run Python migration {self.name}",
                op_kind=self.op_kind,
                target_table=self.target_table,
                transactional=self.atomic,
                separate_tx=self.atomic,
                lock_mode=LockMode.NONE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateExtension(_BaseOp):
    """Install a database-wide extension the schema needs; never dropped by pgdorm."""

    op_kind: ClassVar[str] = "create_extension"
    name: str
    schema: str = EXTENSION_SCHEMA

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = create_extension_ddl(self.name, self.schema)
        return (self._step(ddl, f"Create extension {self.name}", lock=LockMode.NONE),)


def extension_ops(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[CreateExtension]:
    # Create-only: extensions are shared by every schema in the database, so missing ones are
    # added and extra ones (plpgsql, ...) are left alone instead of being reported or dropped.
    return [CreateExtension(name=n) for n in desired.extensions if n not in current.extensions]
