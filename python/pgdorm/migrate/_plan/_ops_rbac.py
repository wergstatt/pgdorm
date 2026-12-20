"""Declarative RBAC role and privilege migration operations."""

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
    TableRef,
    _BaseOp,
    _TableOp,
    as_str,
    dep,
    dep_absent,
    hazard,
    resolve_table_ref,
    split_table,
)
from pgdorm.model import Role

type RoleRef = Role | str
type PrivInput = tuple[Privilege | str, ...] | list[Privilege | str]

_SCHEMA_PRIVS: frozenset[Privilege] = frozenset({Privilege.USAGE, Privilege.CREATE})
_TABLE_PRIVS: frozenset[Privilege] = frozenset(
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
_SEQUENCE_PRIVS: frozenset[Privilege] = frozenset(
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


def _normalize_privs(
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


def _normalize_schema_name(schema: str) -> str:
    if not isinstance(schema, str) or not schema.strip() or "\x00" in schema:
        raise ValueError("RBAC migration op requires a non-empty schema name.")
    return schema.strip()


def _normalize_object_kind(raw: DefaultPrivilegeObject | str) -> DefaultPrivilegeObject:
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


def _role_dep(role_name: str) -> frozenset[OperationDependency]:
    return frozenset() if role_name == "PUBLIC" else frozenset({dep("role", "", "", role_name)})


def _priv_list(privileges: tuple[Privilege, ...]) -> list[str]:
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


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class _SchemaPrivOp(_BaseOp):
    _allowed: ClassVar[frozenset[Privilege]]
    _label: ClassVar[str]
    _dep_kind: ClassVar[str]
    _obj_noun: ClassVar[str]
    _revoke: ClassVar[bool]
    _hazard_suffix: ClassVar[str] = "restricts access."
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]]
    schema: str
    role: RoleRef
    privileges: tuple[Privilege, ...]

    def __init__(
        self,
        *,
        schema: str,
        role: RoleRef,
        privileges: PrivInput,
    ) -> None:
        object.__setattr__(self, "schema", _normalize_schema_name(schema))
        object.__setattr__(self, "role", resolve_role_ref(role))
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(privileges, allowed=self._allowed, label=self._label),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self._revoke:
            return ()
        role = as_str(self.role)
        privs = ", ".join(_priv_list(self.privileges))
        return (
            hazard(
                HazardLevel.BREAKING,
                self.op_kind,
                None,
                f"Revoking {privs} on {self._obj_noun} {self.schema!r} "
                f"from {role!r} {self._hazard_suffix}",
                "Verify active workloads or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        role = as_str(self.role)
        if self._revoke:
            return frozenset({dep_absent(self._dep_kind, self.schema, "", role)})
        return frozenset(
            {dep(self._dep_kind, self.schema, "", role), dep("rbac_grants", self.schema, "")}
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        reqs = {dep("schema", self.schema, ""), *_role_dep(as_str(self.role))}
        if not self._revoke:
            reqs.add(dep("schema_tables", self.schema, ""))
        return frozenset(reqs)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role = as_str(self.role)
        privs = _priv_list(self.privileges)
        verb, prep = ("Revoke", "from") if self._revoke else ("Grant", "to")
        lvl = HazardLevel.BREAKING if self._revoke else HazardLevel.SAFE
        ddl = self._ddl_fn(self.schema, role, privs)
        desc = f"{verb} {', '.join(privs)} on {self._obj_noun} {self.schema} {prep} {role}"
        return (self._step(ddl, desc, lock=LockMode.NONE, hazard=lvl),)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchema(_SchemaPrivOp):
    """Grant schema privileges (`USAGE`, `CREATE`) to a role."""

    op_kind: ClassVar[str] = "grant_schema"
    _allowed: ClassVar[frozenset[Privilege]] = _SCHEMA_PRIVS
    _label: ClassVar[str] = "schema"
    _dep_kind: ClassVar[str] = "schema_grant"
    _obj_noun: ClassVar[str] = "schema"
    _revoke: ClassVar[bool] = False
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.grant_schema
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchema(_SchemaPrivOp):
    """Revoke schema privileges (`USAGE`, `CREATE`) from a role."""

    op_kind: ClassVar[str] = "revoke_schema"
    _allowed: ClassVar[frozenset[Privilege]] = _SCHEMA_PRIVS
    _label: ClassVar[str] = "schema"
    _dep_kind: ClassVar[str] = "schema_grant"
    _obj_noun: ClassVar[str] = "schema"
    _revoke: ClassVar[bool] = True
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.revoke_schema
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class _TablePrivOp(_TableOp):
    _revoke: ClassVar[bool]
    _ddl_fn: ClassVar[Callable[[str, str, str, list[str]], RustCompiledDdl]]
    table: TableRef
    schema: str | None = None
    role: RoleRef
    privileges: tuple[Privilege, ...]

    def __init__(
        self,
        *,
        table: TableRef,
        role: RoleRef,
        privileges: PrivInput,
        schema: str | None = None,
    ) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(
            self, "schema", _normalize_schema_name(schema) if schema is not None else None
        )
        object.__setattr__(self, "role", resolve_role_ref(role))
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(privileges, allowed=_TABLE_PRIVS, label="table"),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self._revoke:
            return ()
        tname, role = self._table_str(), as_str(self.role)
        privs = ", ".join(_priv_list(self.privileges))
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
        role = as_str(self.role)
        if self._revoke:
            return frozenset({dep_absent("table_grant", eff, bare, role)})
        return frozenset(
            {
                dep("table_grant", eff, bare, role),
                dep("rbac_grants", eff, ""),
                dep("rbac_grants", eff, bare),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        eff, bare = split_table(self._table_str(), schema, self.schema)
        reqs = {dep("table", eff, bare), *_role_dep(as_str(self.role))}
        if not self._revoke:
            reqs.add(dep("schema", eff, ""))
            reqs.add(dep("schema_tables", eff, ""))
        return frozenset(reqs)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        role = as_str(self.role)
        privs = _priv_list(self.privileges)
        verb, prep = ("Revoke", "from") if self._revoke else ("Grant", "to")
        lvl = HazardLevel.BREAKING if self._revoke else HazardLevel.SAFE
        ddl = self._ddl_fn(eff, bare, role, privs)
        desc = f"{verb} {', '.join(privs)} on table {bare} {prep} {role}"
        return (self._step(ddl, desc, lock=LockMode.NONE, hazard=lvl),)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantTable(_TablePrivOp):
    """Grant DML/DDL privileges on a table to a role."""

    op_kind: ClassVar[str] = "grant_table"
    _revoke: ClassVar[bool] = False
    _ddl_fn: ClassVar[Callable[[str, str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.grant_table
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeTable(_TablePrivOp):
    """Revoke DML/DDL privileges on a table from a role."""

    op_kind: ClassVar[str] = "revoke_table"
    _revoke: ClassVar[bool] = True
    _ddl_fn: ClassVar[Callable[[str, str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.revoke_table
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchemaSequences(_SchemaPrivOp):
    """Grant privileges on all sequences in a schema to a role."""

    op_kind: ClassVar[str] = "grant_schema_sequences"
    _allowed: ClassVar[frozenset[Privilege]] = _SEQUENCE_PRIVS
    _label: ClassVar[str] = "sequences"
    _dep_kind: ClassVar[str] = "schema_sequences_grant"
    _obj_noun: ClassVar[str] = "sequences in schema"
    _revoke: ClassVar[bool] = False
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.grant_schema_sequences
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchemaSequences(_SchemaPrivOp):
    """Revoke privileges on all sequences in a schema from a role."""

    op_kind: ClassVar[str] = "revoke_schema_sequences"
    _allowed: ClassVar[frozenset[Privilege]] = _SEQUENCE_PRIVS
    _label: ClassVar[str] = "sequences"
    _dep_kind: ClassVar[str] = "schema_sequences_grant"
    _obj_noun: ClassVar[str] = "sequences in schema"
    _revoke: ClassVar[bool] = True
    _hazard_suffix: ClassVar[str] = "restricts sequence access."
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.revoke_schema_sequences
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterDefaultPrivileges(_BaseOp):
    """Alter PostgreSQL default privileges for future tables or sequences in a schema."""

    op_kind: ClassVar[str] = "alter_default_privileges"
    schema: str
    role: RoleRef
    object_kind: DefaultPrivilegeObject
    privileges: tuple[Privilege, ...]
    revoke: bool = False

    def __init__(
        self,
        *,
        schema: str,
        role: RoleRef,
        object_kind: DefaultPrivilegeObject | str,
        privileges: PrivInput,
        revoke: bool = False,
    ) -> None:
        object.__setattr__(self, "schema", _normalize_schema_name(schema))
        object.__setattr__(self, "role", resolve_role_ref(role))
        kind = _normalize_object_kind(object_kind)
        allowed = _TABLE_PRIVS if kind is DefaultPrivilegeObject.TABLES else _SEQUENCE_PRIVS
        label = "table" if kind is DefaultPrivilegeObject.TABLES else "sequences"
        object.__setattr__(self, "object_kind", kind)
        object.__setattr__(
            self,
            "privileges",
            _normalize_privs(privileges, allowed=allowed, label=label),
        )
        object.__setattr__(self, "revoke", revoke)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self.revoke:
            return ()
        role, kind = as_str(self.role), as_str(self.object_kind)
        privs = ", ".join(_priv_list(self.privileges))
        return (
            hazard(
                HazardLevel.BREAKING,
                "revoke_default_privileges",
                None,
                f"Revoking default {privs} on {kind} in schema {self.schema!r} "
                f"from {role!r} restricts access to future objects.",
                "Verify active workloads or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del schema, current
        kind_tag = f"default_{as_str(self.object_kind).lower()}"
        role = as_str(self.role)
        if self.revoke:
            return frozenset({dep_absent(kind_tag, self.schema, "", role)})
        return frozenset(
            {dep(kind_tag, self.schema, "", role), dep("rbac_grants", self.schema, "")}
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        reqs = {dep("schema", self.schema, ""), *_role_dep(as_str(self.role))}
        if not self.revoke:
            reqs.add(dep("schema_tables", self.schema, ""))
        return frozenset(reqs)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role, kind = as_str(self.role), as_str(self.object_kind)
        privs = _priv_list(self.privileges)
        ddl = RustCompiledDdl.alter_default_privileges(
            self.schema, role, kind, privs, revoke=self.revoke
        )
        verb, prep = ("Revoke", "from") if self.revoke else ("Grant", "to")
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
