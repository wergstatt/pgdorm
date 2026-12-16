"""Declarative RBAC role and privilege migration operations."""

from collections.abc import Sequence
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
    TableRef,
    _BaseOp,
    _TableOp,
    dep,
    dep_absent,
    hazard,
    split_table,
)
from pgdorm.model import Role

type RoleRef = Role | str

_SCHEMA_PRIVS: frozenset[str] = frozenset({"USAGE", "CREATE"})
_TABLE_PRIVS: frozenset[str] = frozenset(
    {"SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "ALL"}
)
_SEQUENCE_PRIVS: frozenset[str] = frozenset({"USAGE", "SELECT", "UPDATE", "ALL"})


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


def _normalize_privs(
    privileges: Sequence[Privilege | str], *, allowed: frozenset[str], label: str
) -> tuple[str, ...]:
    if isinstance(privileges, (str, bytes)):
        raise TypeError(f"{label} privileges must be a sequence of Privilege or str, not str.")
    out: list[str] = []
    for raw in privileges:
        if isinstance(raw, Privilege):
            up = raw.value
        elif isinstance(raw, str):
            up = raw.strip().upper()
        else:
            raise TypeError(
                f"{label} privileges entries must be Privilege or str, got {type(raw).__name__}."
            )
        if up not in allowed:
            expected = ", ".join(sorted(allowed))
            raise ValueError(f"Invalid {label} privilege {raw!r}; expected one of {expected}.")
        if up not in out:
            out.append(up)
    if not out:
        raise ValueError(f"{label} privileges must not be empty.")
    return tuple(out)


def _normalize_schema_name(schema: str) -> str:
    if not isinstance(schema, str) or not schema.strip() or "\x00" in schema:
        raise ValueError("RBAC migration op requires a non-empty schema name.")
    return schema.strip()


def _normalize_object_kind(raw: DefaultPrivilegeObject | str) -> str:
    if isinstance(raw, DefaultPrivilegeObject):
        return raw.value
    if isinstance(raw, str):
        try:
            return DefaultPrivilegeObject(raw.strip().upper()).value
        except ValueError:
            pass
    raise ValueError(
        f"Invalid ALTER DEFAULT PRIVILEGES object_kind {raw!r}; expected TABLES or SEQUENCES."
    )


def _role_dep(role_name: str) -> frozenset[OperationDependency]:
    if role_name == "PUBLIC":
        return frozenset()
    return frozenset({dep("role", "", "", role_name)})


def _priv_tuple(privileges: tuple[Privilege | str, ...]) -> list[str]:
    return [str(p) for p in privileges]


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateRole(_BaseOp):
    """Create a cluster-global NOLOGIN NOBYPASSRLS capability role."""

    op_kind: ClassVar[str] = "create_role"
    name: RoleRef

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", resolve_role_ref(self.name, allow_public=False))

    def _name_str(self) -> str:
        return resolve_role_ref(self.name, allow_public=False)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep("role", "", "", self._name_str()), dep("cluster_roles", "", "")})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        rname = self._name_str()
        ddl = RustCompiledDdl.create_role(rname)
        return (self._step(ddl, f"Create role {rname}", lock=LockMode.NONE),)


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantRole(_BaseOp):
    """Grant membership in `role` to `grantee`."""

    op_kind: ClassVar[str] = "grant_role"
    role: RoleRef
    grantee: RoleRef

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "role", resolve_role_ref(self.role, allow_public=False, label="role")
        )
        object.__setattr__(
            self, "grantee", resolve_role_ref(self.grantee, allow_public=False, label="grantee")
        )

    def _pair(self) -> tuple[str, str]:
        return (
            resolve_role_ref(self.role, allow_public=False, label="role"),
            resolve_role_ref(self.grantee, allow_public=False, label="grantee"),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        role, grantee = self._pair()
        return frozenset({dep("role_grant", "", grantee, role)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        role, grantee = self._pair()
        return frozenset({dep("role", "", "", role), dep("role", "", "", grantee)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role, grantee = self._pair()
        ddl = RustCompiledDdl.grant_role(role, grantee)
        return (self._step(ddl, f"Grant role {role} to {grantee}", lock=LockMode.NONE),)


@dataclass(frozen=True, kw_only=True, slots=True)
class RevokeRole(_BaseOp):
    """Revoke membership in `role` from `grantee`."""

    op_kind: ClassVar[str] = "revoke_role"
    role: RoleRef
    grantee: RoleRef

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "role", resolve_role_ref(self.role, allow_public=False, label="role")
        )
        object.__setattr__(
            self, "grantee", resolve_role_ref(self.grantee, allow_public=False, label="grantee")
        )

    def _pair(self) -> tuple[str, str]:
        return (
            resolve_role_ref(self.role, allow_public=False, label="role"),
            resolve_role_ref(self.grantee, allow_public=False, label="grantee"),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        role, grantee = self._pair()
        return (
            hazard(
                HazardLevel.BREAKING,
                "revoke_role",
                None,
                f"Revoking role {role!r} from {grantee!r} removes inherited permissions.",
                "Verify active sessions or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        role, grantee = self._pair()
        return frozenset({dep_absent("role_grant", "", grantee, role)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        role, grantee = self._pair()
        return frozenset({dep("role", "", "", role), dep("role", "", "", grantee)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role, grantee = self._pair()
        ddl = RustCompiledDdl.revoke_role(role, grantee)
        return (
            self._step(
                ddl,
                f"Revoke role {role} from {grantee}",
                lock=LockMode.NONE,
                hazard=HazardLevel.BREAKING,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSchema(_BaseOp):
    """Grant schema privileges (`USAGE`, `CREATE`) to a role."""

    op_kind: ClassVar[str] = "grant_schema"
    schema: str
    role: RoleRef
    privileges: tuple[Privilege | str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema", _normalize_schema_name(self.schema))
        object.__setattr__(self, "role", resolve_role_ref(self.role))
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(self.privileges, allowed=_SCHEMA_PRIVS, label="schema"),
        )

    def _role_str(self) -> str:
        return resolve_role_ref(self.role)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset(
            {
                dep("schema_grant", self.schema, "", self._role_str()),
                dep("rbac_grants", self.schema, ""),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return frozenset(
            {
                dep("schema", self.schema, ""),
                dep("schema_tables", self.schema, ""),
                *_role_dep(self._role_str()),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role = self._role_str()
        privs = _priv_tuple(self.privileges)
        ddl = RustCompiledDdl.grant_schema(self.schema, role, privs)
        return (
            self._step(
                ddl,
                f"Grant {', '.join(privs)} on schema {self.schema} to {role}",
                lock=LockMode.NONE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RevokeSchema(_BaseOp):
    """Revoke schema privileges (`USAGE`, `CREATE`) from a role."""

    op_kind: ClassVar[str] = "revoke_schema"
    schema: str
    role: RoleRef
    privileges: tuple[Privilege | str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema", _normalize_schema_name(self.schema))
        object.__setattr__(self, "role", resolve_role_ref(self.role))
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(self.privileges, allowed=_SCHEMA_PRIVS, label="schema"),
        )

    def _role_str(self) -> str:
        return resolve_role_ref(self.role)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        role = self._role_str()
        privs = ", ".join(_priv_tuple(self.privileges))
        return (
            hazard(
                HazardLevel.BREAKING,
                "revoke_schema",
                None,
                f"Revoking {privs} on schema {self.schema!r} from {role!r} restricts access.",
                "Verify active workloads or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep_absent("schema_grant", self.schema, "", self._role_str())})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return frozenset({dep("schema", self.schema, ""), *_role_dep(self._role_str())})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role = self._role_str()
        privs = _priv_tuple(self.privileges)
        ddl = RustCompiledDdl.revoke_schema(self.schema, role, privs)
        return (
            self._step(
                ddl,
                f"Revoke {', '.join(privs)} on schema {self.schema} from {role}",
                lock=LockMode.NONE,
                hazard=HazardLevel.BREAKING,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantTable(_TableOp):
    """Grant DML/DDL privileges on a table to a role."""

    op_kind: ClassVar[str] = "grant_table"
    table: TableRef
    schema: str | None = None
    role: RoleRef
    privileges: tuple[Privilege | str, ...]

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.schema is not None:
            object.__setattr__(self, "schema", _normalize_schema_name(self.schema))
        object.__setattr__(self, "role", resolve_role_ref(self.role))
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(self.privileges, allowed=_TABLE_PRIVS, label="table"),
        )

    def _role_str(self) -> str:
        return resolve_role_ref(self.role)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del current
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset(
            {
                dep("table_grant", eff, bare, self._role_str()),
                dep("rbac_grants", eff, ""),
                dep("rbac_grants", eff, bare),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset(
            {
                dep("schema", eff, ""),
                dep("table", eff, bare),
                dep("schema_tables", eff, ""),
                *_role_dep(self._role_str()),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        role = self._role_str()
        privs = _priv_tuple(self.privileges)
        ddl = RustCompiledDdl.grant_table(eff, bare, role, privs)
        return (
            self._step(
                ddl,
                f"Grant {', '.join(privs)} on table {bare} to {role}",
                lock=LockMode.NONE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RevokeTable(_TableOp):
    """Revoke DML/DDL privileges on a table from a role."""

    op_kind: ClassVar[str] = "revoke_table"
    table: TableRef
    schema: str | None = None
    role: RoleRef
    privileges: tuple[Privilege | str, ...]

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.schema is not None:
            object.__setattr__(self, "schema", _normalize_schema_name(self.schema))
        object.__setattr__(self, "role", resolve_role_ref(self.role))
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(self.privileges, allowed=_TABLE_PRIVS, label="table"),
        )

    def _role_str(self) -> str:
        return resolve_role_ref(self.role)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        tname, role = self._table_str(), self._role_str()
        privs = ", ".join(_priv_tuple(self.privileges))
        return (
            hazard(
                HazardLevel.BREAKING,
                "revoke_table",
                tname,
                f"Revoking {privs} on table {tname!r} from {role!r} restricts access.",
                "Verify active workloads or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del current
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep_absent("table_grant", eff, bare, self._role_str())})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep("table", eff, bare), *_role_dep(self._role_str())})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        role = self._role_str()
        privs = _priv_tuple(self.privileges)
        ddl = RustCompiledDdl.revoke_table(eff, bare, role, privs)
        return (
            self._step(
                ddl,
                f"Revoke {', '.join(privs)} on table {bare} from {role}",
                lock=LockMode.NONE,
                hazard=HazardLevel.BREAKING,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSchemaSequences(_BaseOp):
    """Grant privileges on all sequences in a schema to a role."""

    op_kind: ClassVar[str] = "grant_schema_sequences"
    schema: str
    role: RoleRef
    privileges: tuple[Privilege | str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema", _normalize_schema_name(self.schema))
        object.__setattr__(self, "role", resolve_role_ref(self.role))
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(self.privileges, allowed=_SEQUENCE_PRIVS, label="sequences"),
        )

    def _role_str(self) -> str:
        return resolve_role_ref(self.role)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset(
            {
                dep("schema_sequences_grant", self.schema, "", self._role_str()),
                dep("rbac_grants", self.schema, ""),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return frozenset(
            {
                dep("schema", self.schema, ""),
                dep("schema_tables", self.schema, ""),
                *_role_dep(self._role_str()),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role = self._role_str()
        privs = _priv_tuple(self.privileges)
        ddl = RustCompiledDdl.grant_schema_sequences(self.schema, role, privs)
        return (
            self._step(
                ddl,
                f"Grant {', '.join(privs)} on sequences in schema {self.schema} to {role}",
                lock=LockMode.NONE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RevokeSchemaSequences(_BaseOp):
    """Revoke privileges on all sequences in a schema from a role."""

    op_kind: ClassVar[str] = "revoke_schema_sequences"
    schema: str
    role: RoleRef
    privileges: tuple[Privilege | str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema", _normalize_schema_name(self.schema))
        object.__setattr__(self, "role", resolve_role_ref(self.role))
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(self.privileges, allowed=_SEQUENCE_PRIVS, label="sequences"),
        )

    def _role_str(self) -> str:
        return resolve_role_ref(self.role)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        role = self._role_str()
        privs = ", ".join(_priv_tuple(self.privileges))
        return (
            hazard(
                HazardLevel.BREAKING,
                "revoke_schema_sequences",
                None,
                f"Revoking {privs} on sequences in schema {self.schema!r} from {role!r} "
                "restricts sequence access.",
                "Verify active workloads or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        return frozenset({dep_absent("schema_sequences_grant", self.schema, "", self._role_str())})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return frozenset({dep("schema", self.schema, ""), *_role_dep(self._role_str())})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role = self._role_str()
        privs = _priv_tuple(self.privileges)
        ddl = RustCompiledDdl.revoke_schema_sequences(self.schema, role, privs)
        return (
            self._step(
                ddl,
                f"Revoke {', '.join(privs)} on sequences in schema {self.schema} from {role}",
                lock=LockMode.NONE,
                hazard=HazardLevel.BREAKING,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterDefaultPrivileges(_BaseOp):
    """Alter PostgreSQL default privileges for future tables or sequences in a schema."""

    op_kind: ClassVar[str] = "alter_default_privileges"
    schema: str
    role: RoleRef
    object_kind: DefaultPrivilegeObject | str
    privileges: tuple[Privilege | str, ...]
    revoke: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema", _normalize_schema_name(self.schema))
        object.__setattr__(self, "role", resolve_role_ref(self.role))
        kind = _normalize_object_kind(self.object_kind)
        allowed = _TABLE_PRIVS if kind == DefaultPrivilegeObject.TABLES.value else _SEQUENCE_PRIVS
        label = "table" if kind == DefaultPrivilegeObject.TABLES.value else "sequences"
        object.__setattr__(self, "object_kind", kind)
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(self.privileges, allowed=allowed, label=label),
        )

    def _role_str(self) -> str:
        return resolve_role_ref(self.role)

    def _kind_str(self) -> str:
        return str(self.object_kind)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self.revoke:
            return ()
        role = self._role_str()
        privs = ", ".join(_priv_tuple(self.privileges))
        return (
            hazard(
                HazardLevel.BREAKING,
                "revoke_default_privileges",
                None,
                f"Revoking default {privs} on {self._kind_str()} in schema {self.schema!r} "
                f"from {role!r} restricts access to future objects.",
                "Verify active workloads or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        kind_tag = f"default_{self._kind_str().lower()}"
        if self.revoke:
            return frozenset({dep_absent(kind_tag, self.schema, "", self._role_str())})
        return frozenset(
            {
                dep(kind_tag, self.schema, "", self._role_str()),
                dep("rbac_grants", self.schema, ""),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        reqs = {dep("schema", self.schema, ""), *_role_dep(self._role_str())}
        if not self.revoke:
            reqs.add(dep("schema_tables", self.schema, ""))
        return frozenset(reqs)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role = self._role_str()
        kind = self._kind_str()
        privs = _priv_tuple(self.privileges)
        ddl = RustCompiledDdl.alter_default_privileges(
            self.schema, role, kind, privs, revoke=self.revoke
        )
        verb = "Revoke" if self.revoke else "Grant"
        prep = "from" if self.revoke else "to"
        desc = f"{verb} default {', '.join(privs)} on {kind} in schema {self.schema} {prep} {role}"
        return (
            self._step(
                ddl,
                desc,
                lock=LockMode.NONE,
                hazard=HazardLevel.BREAKING if self.revoke else HazardLevel.SAFE,
            ),
        )


def role_ops(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[CreateRole]:
    """Emit create-only `CreateRole` ops for declared roles absent from `current`."""
    present = {r.name for r in current.roles}
    return [CreateRole(name=r.name) for r in desired.roles if r.name not in present]
