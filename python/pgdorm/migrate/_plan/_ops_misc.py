"""Row-level security (RLS) and policy migration operations."""

from collections.abc import Sequence
from dataclasses import InitVar, dataclass, field
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    CreatePolicyDdlSpec,
    HazardLevel,
    MigrationHazard,
    MigrationStep,
    PolicySnapshot,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    TableRef,
    _TableOp,
    as_str,
    compile_policy_expr,
    dep,
    dep_absent,
    expr_referenced_columns,
    hazard,
    ident_len_hazards,
    resolve_table_ref,
    split_table,
)
from pgdorm.migrate.enums import PolicyCmd
from pgdorm.model import Expr, Role


@dataclass(frozen=True, kw_only=True, slots=True)
class EnableRls(_TableOp):
    op_kind: ClassVar[str] = "enable_rls"
    table: TableRef
    force: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        out = {dep("rls", eff, bare)}
        if self.force:
            out.add(dep("rls_force", eff, bare))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep("rbac_grants", eff, ""),
                dep("rbac_grants", eff, bare),
            }
        )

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
class ForceRls(_TableOp):
    op_kind: ClassVar[str] = "force_rls"
    table: TableRef
    force: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {dep("rls_force", eff, bare) if self.force else dep_absent("rls_force", eff, bare)}
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        if self.force:
            return frozenset(
                {
                    dep("table", eff, bare),
                    dep("rls", eff, bare),
                    dep("rbac_grants", eff, ""),
                    dep("rbac_grants", eff, bare),
                }
            )
        return frozenset({dep("table", eff, bare)})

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
class DisableRls(_TableOp):
    op_kind: ClassVar[str] = "disable_rls"
    table: TableRef
    disable: bool = True
    no_force: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        out: set[OperationDependency] = set()
        if self.disable:
            out.add(dep_absent("rls", eff, bare))
        if self.no_force:
            out.add(dep_absent("rls_force", eff, bare))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset({dep("table", eff, bare), dep_absent("policy", eff, bare)})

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


def _normalize_policy_cmd(raw: PolicyCmd | str) -> PolicyCmd:
    if isinstance(raw, PolicyCmd):
        return raw
    if isinstance(raw, str):
        try:
            return PolicyCmd(raw.strip().upper())
        except ValueError:
            pass
    raise ValueError(
        f"invalid RLS policy command: {raw!r} (expected ALL, SELECT, INSERT, UPDATE, or DELETE)"
    )


def _validate_policy_clauses(
    cmd: PolicyCmd, using_sql: str | None, with_check_sql: str | None
) -> None:
    if cmd is PolicyCmd.INSERT and using_sql is not None:
        raise ValueError(
            "CreatePolicy with cmd=PolicyCmd.INSERT forbids `using`; "
            "PostgreSQL FOR INSERT policies only accept `with_check`."
        )
    if cmd in (PolicyCmd.SELECT, PolicyCmd.DELETE) and with_check_sql is not None:
        raise ValueError(
            f"CreatePolicy with cmd=PolicyCmd.{cmd.name} forbids `with_check`; "
            f"PostgreSQL FOR {cmd.value} policies only accept `using`."
        )
    if using_sql is None and with_check_sql is None:
        raise ValueError("CreatePolicy requires at least one of `using` or `with_check`.")


def _normalize_policy_roles(roles: Sequence[Role | str]) -> tuple[str, ...]:
    if isinstance(roles, (str, bytes, Role)):
        raise TypeError("CreatePolicy(roles=...) expects a sequence of Role or str.")
    out: list[str] = []
    for entry in roles:
        if isinstance(entry, Role):
            resolved = entry.name
        elif isinstance(entry, str):
            stripped = entry.strip()
            if not stripped:
                raise ValueError("CreatePolicy(roles=...) entries must be non-empty.")
            resolved = "PUBLIC" if stripped.upper() == "PUBLIC" else stripped
        else:
            raise TypeError(
                f"CreatePolicy(roles=...) entries must be Role or str, got {type(entry).__name__}."
            )
        if resolved not in out:
            out.append(resolved)
    return tuple(out)


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicy(_TableOp):
    op_kind: ClassVar[str] = "create_policy"
    table: TableRef
    name: str
    using: InitVar[Expr[bool] | None] = None
    with_check: InitVar[Expr[bool] | None] = None
    cmd: PolicyCmd | str = PolicyCmd.ALL
    permissive: bool = True
    roles: tuple[Role | str, ...] = ()
    using_sql: str | None = field(init=False)
    with_check_sql: str | None = field(init=False)

    def _init_validated(
        self,
        *,
        name: str,
        raw_cmd: PolicyCmd | str,
        using_sql: str | None,
        with_check_sql: str | None,
        roles: Sequence[Role | str],
    ) -> None:
        if not name.strip():
            raise ValueError("CreatePolicy requires a non-empty policy `name`.")
        cmd = _normalize_policy_cmd(raw_cmd)
        _validate_policy_clauses(cmd, using_sql, with_check_sql)
        object.__setattr__(self, "cmd", cmd)
        object.__setattr__(self, "roles", _normalize_policy_roles(roles))
        object.__setattr__(self, "using_sql", using_sql)
        object.__setattr__(self, "with_check_sql", with_check_sql)

    def __post_init__(self, using: Expr[bool] | None, with_check: Expr[bool] | None) -> None:
        super().__post_init__()
        self._init_validated(
            name=self.name,
            raw_cmd=self.cmd,
            using_sql=compile_policy_expr(using, label="using"),
            with_check_sql=compile_policy_expr(with_check, label="with_check"),
            roles=self.roles,
        )

    @classmethod
    def from_snapshot(cls, table: TableRef, policy: PolicySnapshot) -> CreatePolicy:
        """Build a `CreatePolicy` op from a compiled `PolicySnapshot` (declarative diffing)."""
        inst = object.__new__(cls)
        object.__setattr__(inst, "table", resolve_table_ref(table))
        object.__setattr__(inst, "name", policy.name)
        object.__setattr__(inst, "permissive", policy.permissive)
        inst._init_validated(
            name=policy.name,
            raw_cmd=policy.cmd,
            using_sql=policy.using_sql,
            with_check_sql=policy.with_check_sql,
            roles=policy.roles,
        )
        return inst

    def _role_names(self) -> tuple[str, ...]:
        return tuple(as_str(r) for r in self.roles)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset({dep("policy", eff, bare, self.name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tname = self._table_str()
        eff, bare = split_table(tname, schema)
        req = {
            dep("table", eff, bare),
            dep("all_tables", "", ""),
            dep("rls", eff, bare),
            dep("rls_force", eff, bare),
            dep("rbac_grants", eff, ""),
            dep("rbac_grants", eff, bare),
            dep_absent("policy", eff, bare, self.name),
            *(dep("role", "", "", r) for r in self._role_names() if r != "PUBLIC"),
        }
        known = known_cols_by_table.get(tname) or known_cols_by_table.get(bare, set())
        for expr_sql in (self.using_sql, self.with_check_sql):
            if expr_sql is not None:
                req.update(
                    dep("col", eff, bare, c) for c in expr_referenced_columns(expr_sql, known)
                )
        return frozenset(req)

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
                roles=self._role_names(),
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
class DropPolicy(_TableOp):
    op_kind: ClassVar[str] = "drop_policy"
    table: TableRef
    name: str
    if_exists: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep_absent("policy", eff, bare, self.name),
                dep_absent("policy", eff, bare),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep("rbac_grants", eff, ""),
                dep("rbac_grants", eff, bare),
            }
        )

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
