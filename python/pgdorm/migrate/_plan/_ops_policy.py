"""Row-Level Security policy operations (`EnableRls`, `ForceRls`, `DisableRls`, policies)."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import (
    MigrationHazard,
    MigrationStep,
    PolicySnapshot,
)
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    RoleRef,
    TableRef,
    _TableOp,
    check_ident_length,
    dep,
    extract_referenced_cols,
    lookup_table_snapshot,
    resolve_role_ref,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate.enums import DependencyState, HazardLevel, PolicyCmd
from pgdorm.model import BoolPredicate, Expr, ExprBase, JsonValue, Policy, Role
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class EnableRls(_TableOp):
    """Enable (and optionally force) Row-Level Security on a table."""

    op_kind: ClassVar[str] = "enable_rls"
    force: bool = False

    def __init__(self, *, table: TableRef, force: bool = False) -> None:
        set_fields(self, table=resolve_table_ref(table), force=force)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("rls", ctx.schema, ctx.table)}
        if self.force:
            deps.add(dep("rls_force", ctx.schema, ctx.table))
        return frozenset(deps)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("rbac_grants", ctx.schema, ""),
                dep("rbac_grants", ctx.schema, ctx.table),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.enable_rls(ctx.schema, ctx.table, force=False),
            f"Enable RLS on {ctx.table}",
            hazard_level=HazardLevel.LOCK_SENSITIVE,
        )
        if self.force:
            yield ctx.step(
                CompiledDdl.enable_rls(ctx.schema, ctx.table, force=True),
                f"Force RLS on {ctx.table}",
                op_kind="force_rls",
                hazard_level=HazardLevel.LOCK_SENSITIVE,
            )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class ForceRls(_TableOp):
    """Toggle `FORCE ROW LEVEL SECURITY` / `NO FORCE ROW LEVEL SECURITY`."""

    op_kind: ClassVar[str] = "force_rls"
    force: bool = True

    def __init__(self, *, table: TableRef, force: bool = True) -> None:
        set_fields(self, table=resolve_table_ref(table), force=force)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if not self.force:
            return (
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="no_force_rls",
                    message=(
                        f"Removing FORCE ROW LEVEL SECURITY on '{self.table}' "
                        "lets table owner bypass RLS"
                    ),
                    table=self.table,
                ),
            )
        return ()

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        state = DependencyState.PRESENT if self.force else DependencyState.ABSENT
        return frozenset({dep("rls_force", ctx.schema, ctx.table, state=state)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        if not self.force:
            return frozenset({dep("table", ctx.schema, ctx.table)})
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("rls", ctx.schema, ctx.table),
                dep("rbac_grants", ctx.schema, ""),
                dep("rbac_grants", ctx.schema, ctx.table),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = (
            CompiledDdl.enable_rls(ctx.schema, ctx.table, force=True)
            if self.force
            else CompiledDdl.disable_rls(ctx.schema, ctx.table, no_force=True)
        )
        yield ctx.step(
            ddl,
            f"{'Force' if self.force else 'Unforce'} RLS on {ctx.table}",
            hazard_level=HazardLevel.LOCK_SENSITIVE if self.force else HazardLevel.BREAKING,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DisableRls(_TableOp):
    """Disable Row-Level Security (and optionally clear `FORCE` first)."""

    op_kind: ClassVar[str] = "disable_rls"
    no_force: bool = True

    def __init__(self, *, table: TableRef, no_force: bool = True) -> None:
        set_fields(self, table=resolve_table_ref(table), no_force=no_force)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="disable_rls",
                message=f"Disabling Row-Level Security on '{self.table}' exposes all rows",
                table=self.table,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("rls", ctx.schema, ctx.table, state=DependencyState.ABSENT)}
        if self.no_force:
            deps.add(dep("rls_force", ctx.schema, ctx.table, state=DependencyState.ABSENT))
        return frozenset(deps)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("policy", ctx.schema, ctx.table, state=DependencyState.ABSENT),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        if self.no_force:
            yield ctx.step(
                CompiledDdl.disable_rls(ctx.schema, ctx.table, no_force=True),
                f"Unforce RLS on {ctx.table}",
                hazard_level=HazardLevel.BREAKING,
            )
        yield ctx.step(
            CompiledDdl.disable_rls(ctx.schema, ctx.table, no_force=False),
            f"Disable RLS on {ctx.table}",
            hazard_level=HazardLevel.BREAKING,
        )


def _normalize_policy_cmd(raw: object) -> PolicyCmd:
    if isinstance(raw, PolicyCmd):
        return raw
    if isinstance(raw, str):
        try:
            return PolicyCmd(raw.strip().upper())
        except ValueError:
            pass
    raise ValueError(f"invalid RLS policy command: {raw!r}")


def _normalize_policy_role_entry(entry: object) -> str:
    if isinstance(entry, str):
        clean = entry.strip()
        if not clean:
            raise ValueError("CreatePolicy role name must be non-empty")
        return "PUBLIC" if clean.upper() == "PUBLIC" else clean
    if isinstance(entry, Role):
        return resolve_role_ref(entry)
    msg = f"CreatePolicy `roles` entries must be Role or str, got {type(entry).__name__}"
    raise TypeError(msg)


def _normalize_policy_roles(roles: object) -> tuple[str, ...]:
    if isinstance(roles, (str, bytes)) or not isinstance(roles, Sequence):
        raise TypeError("CreatePolicy `roles` expects a sequence of Role or str")
    seen: list[str] = []
    for entry in roles:
        norm = _normalize_policy_role_entry(entry)
        if norm not in seen:
            seen.append(norm)
    return tuple(seen) or ("PUBLIC",)


def _compile_policy_expr(expr: object) -> str | None:
    if expr is None:
        return None
    if isinstance(expr, str):
        raise TypeError("CreatePolicy requires a typed pg.Expr, not raw SQL str")
    if isinstance(expr, ExprBase):
        return expr.to_policy_sql()
    raise TypeError(f"CreatePolicy requires a typed pg.Expr or None, got {type(expr).__name__}")


def _validate_policy_shape(
    name: str,
    cmd: PolicyCmd,
    using_sql: str | None,
    with_check_sql: str | None,
) -> None:
    if not name or not name.strip():
        raise ValueError("CreatePolicy requires a non-empty policy `name`")
    if cmd is PolicyCmd.INSERT and using_sql is not None:
        raise ValueError("PolicyCmd.INSERT forbids `using` clause; use `with_check` instead")
    if cmd is PolicyCmd.SELECT and with_check_sql is not None:
        raise ValueError("PolicyCmd.SELECT forbids `with_check` clause; use `using` instead")
    if cmd is PolicyCmd.DELETE and with_check_sql is not None:
        raise ValueError("PolicyCmd.DELETE forbids `with_check` clause; use `using` instead")


def _validate_policy_clauses(
    name: str,
    cmd: PolicyCmd,
    using_sql: str | None,
    with_check_sql: str | None,
) -> None:
    _validate_policy_shape(name, cmd, using_sql, with_check_sql)
    if using_sql is None and with_check_sql is None:
        raise ValueError("CreatePolicy requires at least one of `using` or `with_check`")


def _extract_policy_from_model(raw: object) -> PolicySnapshot:
    if isinstance(raw, PolicySnapshot):
        return raw
    if isinstance(raw, Policy):
        return PolicySnapshot(
            name=raw.name.strip(),
            permissive=raw.permissive,
            cmd=raw.cmd,
            roles=raw.roles or ("PUBLIC",),
            using_sql=raw.using_sql,
            with_check_sql=raw.with_check_sql,
        )
    raise TypeError(f"Expected PolicySnapshot or pg.Policy, got {type(raw).__name__}")


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreatePolicy(_TableOp):
    """Create a Row-Level Security policy from a `Policy`, `PolicySnapshot`, or inline args."""

    op_kind: ClassVar[str] = "create_policy"
    policy: PolicySnapshot
    name: str
    permissive: bool
    cmd: PolicyCmd
    roles: tuple[str, ...]
    using: None = None
    with_check: None = None

    def __init__(
        self,
        *,
        table: TableRef,
        policy: PolicySnapshot | Policy | None = None,
        name: str | None = None,
        permissive: bool | None = None,
        cmd: PolicyCmd | str | None = None,
        roles: Sequence[RoleRef] | None = None,
        using: Expr | BoolPredicate | None = None,
        with_check: Expr | BoolPredicate | None = None,
    ) -> None:
        tbl = resolve_table_ref(table)
        inline_set = any(v is not None for v in (name, permissive, cmd, roles, using, with_check))
        if policy is not None:
            if inline_set:
                raise ValueError(
                    "CreatePolicy `policy=` cannot be combined with inline policy fields"
                )
            snap = _extract_policy_from_model(policy)
            _validate_policy_shape(snap.name, snap.cmd, snap.using_sql, snap.with_check_sql)
        else:
            if name is None:
                raise ValueError("CreatePolicy requires either `policy=` or `name=`")
            cmd_val = _normalize_policy_cmd(PolicyCmd.ALL if cmd is None else cmd)
            roles_val = _normalize_policy_roles(("PUBLIC",) if roles is None else roles)
            snap = PolicySnapshot(
                name=name.strip(),
                permissive=True if permissive is None else bool(permissive),
                cmd=cmd_val,
                roles=roles_val,
                using_sql=_compile_policy_expr(using),
                with_check_sql=_compile_policy_expr(with_check),
            )
            _validate_policy_clauses(snap.name, snap.cmd, snap.using_sql, snap.with_check_sql)
        set_fields(
            self,
            table=tbl,
            policy=snap,
            name=snap.name,
            permissive=snap.permissive,
            cmd=snap.cmd,
            roles=snap.roles,
            using=None,
            with_check=None,
        )

    @property
    def using_sql(self) -> str | None:
        return self.policy.using_sql

    @property
    def with_check_sql(self) -> str | None:
        return self.policy.with_check_sql

    @classmethod
    def from_snapshot(cls, table: TableRef, policy: PolicySnapshot) -> CreatePolicy:
        return cls(table=table, policy=policy)

    def to_dict(self) -> dict[str, JsonValue]:
        return {"op_kind": self.op_kind, "table": self.table, "policy": self.policy.to_dict()}

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.policy.name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("policy", ctx.schema, ctx.table, self.policy.name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        kcols = ctx.known_cols()
        cols = extract_referenced_cols(self.policy.using_sql, kcols) | extract_referenced_cols(
            self.policy.with_check_sql, kcols
        )
        deps = {
            dep("table", ctx.schema, ctx.table),
            dep("all_tables", "", ""),
            dep("rbac_grants", ctx.schema, ""),
            dep("rbac_grants", ctx.schema, ctx.table),
            dep("rls", ctx.schema, ctx.table),
            dep("rls_force", ctx.schema, ctx.table),
            dep("policy", ctx.schema, ctx.table, self.policy.name, DependencyState.ABSENT),
            *(dep("col", ctx.schema, ctx.table, c) for c in cols),
            *(dep("col_type", ctx.schema, ctx.table, c) for c in cols),
        }
        for role in self.policy.roles:
            if role != "PUBLIC":
                deps.add(dep("role", "", "", role))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        p = self.policy
        _validate_policy_clauses(p.name, p.cmd, p.using_sql, p.with_check_sql)
        ddl = CompiledDdl.create_policy(
            ctx.schema,
            ctx.table,
            p.name,
            cmd=p.cmd.value,
            roles=p.roles,
            using_sql=p.using_sql,
            with_check_sql=p.with_check_sql,
            permissive=p.permissive,
        )
        yield ctx.step(
            ddl,
            f"Create policy {p.name} on {ctx.table}",
            hazard_level=HazardLevel.LOCK_SENSITIVE,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropPolicy(_TableOp):
    """Drop an RLS policy (`DROP POLICY [IF EXISTS] ... ON ...`)."""

    op_kind: ClassVar[str] = "drop_policy"
    name: str
    if_exists: bool = True

    def __init__(self, *, table: TableRef, name: str, if_exists: bool = True) -> None:
        set_fields(self, table=resolve_table_ref(table), name=name, if_exists=if_exists)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="drop_policy",
                message=f"Dropping RLS policy '{self.name}' on '{self.table}' alters row access",
                table=self.table,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {
            dep("policy", ctx.schema, ctx.table, self.name, DependencyState.ABSENT),
            dep("policy", ctx.schema, ctx.table, state=DependencyState.ABSENT),
        }
        tbl = lookup_table_snapshot(ctx.current, ctx.schema, ctx.table)
        if tbl is not None:
            known = {c.name for c in tbl.columns}
            for pol in tbl.policies:
                if pol.name == self.name:
                    ref_cols = extract_referenced_cols(pol.using_sql, known) | (
                        extract_referenced_cols(pol.with_check_sql, known)
                    )
                    for col_name in ref_cols:
                        deps.add(
                            dep("col_dep", ctx.schema, ctx.table, col_name, DependencyState.ABSENT)
                        )
        return frozenset(deps)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("rbac_grants", ctx.schema, ""),
                dep("rbac_grants", ctx.schema, ctx.table),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.drop_policy(ctx.schema, ctx.table, self.name, if_exists=self.if_exists)
        yield ctx.step(
            ddl,
            f"Drop policy {self.name} on {ctx.table}",
            hazard_level=HazardLevel.BREAKING,
            idempotent_if_exists=self.if_exists,
        )
