"""RBAC role normalization helpers and role lifecycle migration operations."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _BaseOp,
    as_str,
    dep,
    dep_absent,
    hazard,
)
from pgdorm.model import Role

type RoleRef = Role | str
type PrivInput = tuple[Privilege | str, ...] | list[Privilege | str]

SCHEMA_PRIVS: frozenset[Privilege] = frozenset({Privilege.USAGE, Privilege.CREATE})
TABLE_PRIVS: frozenset[Privilege] = frozenset(
    {
        Privilege.SELECT,
        Privilege.INSERT,
        Privilege.UPDATE,
        Privilege.DELETE,
        Privilege.TRUNCATE,
        Privilege.REFERENCES,
        Privilege.TRIGGER,
        Privilege.ALL,
    }
)
SEQUENCE_PRIVS: frozenset[Privilege] = frozenset(
    {Privilege.USAGE, Privilege.SELECT, Privilege.UPDATE, Privilege.ALL}
)


def resolve_role_ref(role: RoleRef, *, allow_public: bool = True, label: str = "role") -> str:
    """Resolve a `pg.Role` or role name string into a canonical PostgreSQL role identifier."""
    if isinstance(role, Role):
        name = role.name
    elif isinstance(role, str):
        name = role.strip()
    else:
        raise TypeError(f"Expected a pg.Role or str for {label}, got {type(role).__name__}.")
    if not name or "\x00" in name:
        raise ValueError(f"RBAC migration op requires a non-empty {label} name.")
    if name.upper() == "PUBLIC":
        if not allow_public:
            raise ValueError(f"RBAC migration op {label} cannot be the pseudo-role PUBLIC.")
        return "PUBLIC"
    return name


def normalize_privs(
    privileges: PrivInput, *, allowed: frozenset[Privilege], label: str
) -> tuple[Privilege, ...]:
    if isinstance(privileges, (str, bytes)):
        raise TypeError(f"{label} privileges must be a sequence of Privilege or str, not str.")
    out: list[Privilege] = []
    for raw in privileges:
        if isinstance(raw, Privilege):
            priv = raw
        elif isinstance(raw, str):
            try:
                priv = Privilege(raw.strip().upper())
            except ValueError:
                expected = ", ".join(sorted(p.value for p in allowed))
                raise ValueError(
                    f"Invalid {label} privilege {raw!r}; expected one of {expected}."
                ) from None
        else:
            raise TypeError(
                f"{label} privileges entries must be Privilege or str, got {type(raw).__name__}."
            )
        if priv not in allowed:
            expected = ", ".join(sorted(p.value for p in allowed))
            raise ValueError(f"Invalid {label} privilege {raw!r}; expected one of {expected}.")
        if priv not in out:
            out.append(priv)
    if not out:
        raise ValueError(f"{label} privileges must not be empty.")
    return tuple(out)


def normalize_schema_name(schema: str) -> str:
    if not isinstance(schema, str) or not schema.strip() or "\x00" in schema:
        raise ValueError("RBAC migration op requires a non-empty schema name.")
    return schema.strip()


def normalize_object_kind(raw: DefaultPrivilegeObject | str) -> DefaultPrivilegeObject:
    if isinstance(raw, DefaultPrivilegeObject):
        return raw
    if isinstance(raw, str):
        try:
            return DefaultPrivilegeObject(raw.strip().upper())
        except ValueError:
            pass
    raise ValueError(
        f"Invalid ALTER DEFAULT PRIVILEGES object_kind {raw!r}; expected TABLES or SEQUENCES."
    )


def role_dep(role_name: str) -> frozenset[OperationDependency]:
    return frozenset() if role_name == "PUBLIC" else frozenset({dep("role", "", "", role_name)})


def priv_list(privileges: tuple[Privilege, ...]) -> list[str]:
    return [p.value for p in privileges]


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateRole(_BaseOp):
    """Create a cluster-global NOLOGIN NOBYPASSRLS capability role."""

    op_kind: ClassVar[str] = "create_role"
    name: RoleRef

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", resolve_role_ref(self.name, allow_public=False))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep("role", "", "", as_str(self.name)), dep("cluster_roles", "", "")})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        rname = as_str(self.name)
        return (
            self._step(
                RustCompiledDdl.create_role(rname), f"Create role {rname}", lock=LockMode.NONE
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _RolePairOp(_BaseOp):
    _revoke: ClassVar[bool]
    _ddl_fn: ClassVar[Callable[[str, str], RustCompiledDdl]]
    role: RoleRef
    grantee: RoleRef

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "role", resolve_role_ref(self.role, allow_public=False, label="role")
        )
        object.__setattr__(
            self, "grantee", resolve_role_ref(self.grantee, allow_public=False, label="grantee")
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        role, grantee = as_str(self.role), as_str(self.grantee)
        item = (
            dep_absent("role_grant", "", grantee, role)
            if self._revoke
            else dep("role_grant", "", grantee, role)
        )
        return frozenset({item})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return frozenset(
            {dep("role", "", "", as_str(self.role)), dep("role", "", "", as_str(self.grantee))}
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role, grantee = as_str(self.role), as_str(self.grantee)
        verb, prep = ("Revoke", "from") if self._revoke else ("Grant", "to")
        lvl = HazardLevel.BREAKING if self._revoke else HazardLevel.SAFE
        ddl = self._ddl_fn(role, grantee)
        return (
            self._step(ddl, f"{verb} role {role} {prep} {grantee}", lock=LockMode.NONE, hazard=lvl),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantRole(_RolePairOp):
    """Grant membership in `role` to `grantee`."""

    op_kind: ClassVar[str] = "grant_role"
    _revoke: ClassVar[bool] = False
    _ddl_fn: ClassVar[Callable[[str, str], RustCompiledDdl]] = RustCompiledDdl.grant_role


@dataclass(frozen=True, kw_only=True, slots=True)
class RevokeRole(_RolePairOp):
    """Revoke membership in `role` from `grantee`."""

    op_kind: ClassVar[str] = "revoke_role"
    _revoke: ClassVar[bool] = True
    _ddl_fn: ClassVar[Callable[[str, str], RustCompiledDdl]] = RustCompiledDdl.revoke_role

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        role, grantee = as_str(self.role), as_str(self.grantee)
        return (
            hazard(
                HazardLevel.BREAKING,
                "revoke_role",
                None,
                f"Revoking role {role!r} from {grantee!r} removes inherited permissions.",
                "Verify active sessions or pass allow_breaking=True.",
            ),
        )


def role_ops(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[CreateRole]:
    """Emit create-only `CreateRole` ops for declared roles absent from `current`."""
    present = {r.name for r in current.roles}
    return [CreateRole(name=r.name) for r in desired.roles if r.name not in present]
