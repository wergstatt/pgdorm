"""Declarative RBAC migration operations (roles, memberships, schema grants)."""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    RoleRef,
    _OpBase,
    check_ident_length,
    dep,
    resolve_role_ref,
    set_fields,
)
from pgdorm.migrate.enums import (
    DefaultPrivilegeObject,
    DependencyState,
    HazardLevel,
    LockMode,
    Privilege,
)
from pgdorm.query._internal import CompiledDdl

_SCHEMA_PRIVS: frozenset[Privilege] = frozenset({Privilege.USAGE, Privilege.CREATE, Privilege.ALL})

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

_SEQ_PRIVS: frozenset[Privilege] = frozenset(
    {Privilege.USAGE, Privilege.SELECT, Privilege.UPDATE, Privilege.ALL}
)


def _normalize_schema_name(schema: str) -> str:
    clean = schema.strip()
    if not clean or "\x00" in clean:
        raise ValueError("Expected non-empty schema name")
    return clean


type PrivilegeInput = tuple[Privilege | str, ...] | list[Privilege | str]


def _normalize_privileges(
    raw: PrivilegeInput,
    *,
    allowed: frozenset[Privilege],
    label: str,
) -> tuple[Privilege, ...]:
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise TypeError(f"privileges must be a sequence (not str), got {type(raw).__name__}")
    if not raw:
        raise ValueError(f"{label} privileges must not be empty")
    seen: list[Privilege] = []
    for entry in raw:
        if isinstance(entry, Privilege):
            priv = entry
        elif isinstance(entry, str):
            try:
                priv = Privilege(entry.strip().upper())
            except ValueError as exc:
                raise ValueError(f"Invalid {label} privilege: {entry!r}") from exc
        else:
            raise TypeError(
                f"privileges entries must be Privilege or str, got {type(entry).__name__}"
            )
        if priv not in allowed:
            raise ValueError(f"Invalid {label} privilege: {priv.value!r}")
        if priv not in seen:
            seen.append(priv)
    return tuple(seen)


def _privs_sql(privs: tuple[Privilege, ...]) -> str:
    return ", ".join(p.value for p in privs)


@dataclass(frozen=True, kw_only=True, slots=True)
class _ClusterOp(_OpBase):
    """Base for cluster-wide operations with no target schema."""

    def _resolve_target(
        self,
        default_schema: str,
        current: SchemaSnapshot | None,
        target: SchemaSnapshot | None,
    ) -> tuple[str, str, str | None, str | None]:
        return default_schema, "", None, None


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreateRole(_ClusterOp):
    """Create a NOLOGIN NOBYPASSRLS role."""

    op_kind: ClassVar[str] = "create_role"
    name: str

    def __init__(self, *, name: RoleRef) -> None:
        set_fields(self, name=resolve_role_ref(name, allow_public=False))

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.name)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("role", "", "", self.name), dep("cluster_roles", "", "")})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.create_role(self.name, login=False, bypassrls=False),
            f"Create role {self.name}",
            lock_mode=LockMode.NONE,
            retry_on_lock_timeout=False,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class UnmanageRole(_ClusterOp):
    """Stop managing a role in `pgdorm` without executing `DROP ROLE`."""

    op_kind: ClassVar[str] = "unmanage_role"
    name: str

    def __init__(self, *, name: RoleRef) -> None:
        set_fields(self, name=resolve_role_ref(name, allow_public=False))

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return ()

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("unmanage_role", "", "", self.name, DependencyState.ABSENT)})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        return iter(())


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class _RoleMembershipOp(_ClusterOp):
    """Shared specification for `GrantRole` and `RevokeRole`."""

    _is_revoke: ClassVar[bool]
    role: str
    grantee: str

    def __init__(self, *, role: RoleRef, grantee: RoleRef) -> None:
        gr = resolve_role_ref(grantee, allow_public=True)
        if gr == "PUBLIC":
            raise ValueError(f"{type(self).__name__} grantee cannot be the pseudo-role PUBLIC")
        set_fields(self, role=resolve_role_ref(role, allow_public=False), grantee=gr)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if not self._is_revoke:
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="revoke_role",
                message=f"Revoking role '{self.role}' from '{self.grantee}' removes privileges",
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        state = DependencyState.ABSENT if self._is_revoke else DependencyState.PRESENT
        return frozenset({dep("role_grant", "", self.grantee, self.role, state)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("role", "", "", self.role), dep("role", "", "", self.grantee)})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        if self._is_revoke:
            ddl = CompiledDdl.revoke_role(self.role, self.grantee)
            desc = f"Revoke role {self.role} from {self.grantee}"
            hz = HazardLevel.BREAKING
        else:
            ddl = CompiledDdl.grant_role(self.role, self.grantee)
            desc = f"Grant role {self.role} to {self.grantee}"
            hz = HazardLevel.SAFE
        yield ctx.step(
            ddl, desc, lock_mode=LockMode.NONE, hazard_level=hz, retry_on_lock_timeout=False
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantRole(_RoleMembershipOp):
    """Grant role membership (`GRANT <role> TO <grantee>`)."""

    op_kind: ClassVar[str] = "grant_role"
    _is_revoke: ClassVar[bool] = False


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeRole(_RoleMembershipOp):
    """Revoke role membership (`REVOKE <role> FROM <grantee>`)."""

    op_kind: ClassVar[str] = "revoke_role"
    _is_revoke: ClassVar[bool] = True


type _SchemaPrivDdlFn = Callable[[str, str, tuple[str, ...]], CompiledDdl]


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class _SchemaPrivOp(_OpBase):
    """Shared specification for schema and schema-sequence grant/revoke pairs."""

    _is_revoke: ClassVar[bool]
    _allowed_privs: ClassVar[frozenset[Privilege]]
    _priv_label: ClassVar[str]
    _dep_kind: ClassVar[str]
    _target_desc: ClassVar[str]
    _hazard_noun: ClassVar[str]
    _ddl_fn: ClassVar[_SchemaPrivDdlFn]
    schema: str
    role: str
    privileges: tuple[Privilege, ...]

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None:
        set_fields(
            self,
            schema=_normalize_schema_name(schema),
            role=resolve_role_ref(role),
            privileges=_normalize_privileges(
                privileges, allowed=self._allowed_privs, label=self._priv_label
            ),
        )

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if not self._is_revoke:
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code=self.op_kind,
                message=f"Revoking {self._hazard_noun} '{self.schema}' from '{self.role}'",
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        if self._is_revoke:
            return frozenset(
                {dep(self._dep_kind, self.schema, "", self.role, DependencyState.ABSENT)}
            )
        return frozenset(
            {
                dep(self._dep_kind, self.schema, "", self.role),
                dep("rbac_grants", self.schema, ""),
            }
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("schema", self.schema, "")}
        if not self._is_revoke:
            deps.add(dep("schema_tables", self.schema, ""))
        if self.role != "PUBLIC":
            deps.add(dep("role", "", "", self.role))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = type(self)._ddl_fn(self.schema, self.role, tuple(p.value for p in self.privileges))
        verb, prep = ("Revoke", "from") if self._is_revoke else ("Grant", "to")
        privs = _privs_sql(self.privileges)
        desc = f"{verb} {privs} on {self._target_desc} {self.schema} {prep} {self.role}"
        yield ctx.step(
            ddl,
            desc,
            lock_mode=LockMode.NONE,
            hazard_level=HazardLevel.BREAKING if self._is_revoke else HazardLevel.SAFE,
            retry_on_lock_timeout=False,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchema(_SchemaPrivOp):
    """Grant schema-level privileges (`GRANT USAGE, CREATE ON SCHEMA ... TO ...`)."""

    op_kind: ClassVar[str] = "grant_schema"
    _is_revoke: ClassVar[bool] = False
    _allowed_privs: ClassVar[frozenset[Privilege]] = _SCHEMA_PRIVS
    _priv_label: ClassVar[str] = "schema"
    _dep_kind: ClassVar[str] = "schema_grant"
    _target_desc: ClassVar[str] = "schema"
    _hazard_noun: ClassVar[str] = "privileges on schema"
    _ddl_fn: ClassVar[_SchemaPrivDdlFn] = CompiledDdl.grant_schema


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchema(_SchemaPrivOp):
    """Revoke schema-level privileges."""

    op_kind: ClassVar[str] = "revoke_schema"
    _is_revoke: ClassVar[bool] = True
    _allowed_privs: ClassVar[frozenset[Privilege]] = _SCHEMA_PRIVS
    _priv_label: ClassVar[str] = "schema"
    _dep_kind: ClassVar[str] = "schema_grant"
    _target_desc: ClassVar[str] = "schema"
    _hazard_noun: ClassVar[str] = "privileges on schema"
    _ddl_fn: ClassVar[_SchemaPrivDdlFn] = CompiledDdl.revoke_schema


def _coerce_default_priv_obj(raw: object) -> DefaultPrivilegeObject:
    if isinstance(raw, DefaultPrivilegeObject):
        return raw
    try:
        return DefaultPrivilegeObject(str(raw).strip().upper())
    except ValueError as exc:
        raise ValueError(f"Invalid object_kind: {raw!r}") from exc


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterDefaultPrivileges(_OpBase):
    """Grant or revoke `ALTER DEFAULT PRIVILEGES IN SCHEMA ...`."""

    op_kind: ClassVar[str] = "alter_default_privileges"
    schema: str
    role: str
    object_kind: DefaultPrivilegeObject
    privileges: tuple[Privilege, ...]
    revoke: bool = False

    def __init__(
        self,
        *,
        schema: str,
        role: RoleRef,
        object_kind: DefaultPrivilegeObject | str,
        privileges: PrivilegeInput,
        revoke: bool = False,
    ) -> None:
        kind = _coerce_default_priv_obj(object_kind)
        allowed = _TABLE_PRIVS if kind is DefaultPrivilegeObject.TABLES else _SEQ_PRIVS
        label = "table" if kind is DefaultPrivilegeObject.TABLES else "sequence"
        set_fields(
            self,
            schema=_normalize_schema_name(schema),
            role=resolve_role_ref(role),
            object_kind=kind,
            privileges=_normalize_privileges(privileges, allowed=allowed, label=label),
            revoke=revoke,
        )

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if self.revoke:
            return (
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="revoke_default_privileges",
                    message=(
                        f"Revoking default privileges in schema '{self.schema}' from '{self.role}'"
                    ),
                ),
            )
        return ()

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        kind = (
            "default_tables"
            if self.object_kind is DefaultPrivilegeObject.TABLES
            else "default_sequences"
        )
        if self.revoke:
            return frozenset({dep(kind, self.schema, "", self.role, DependencyState.ABSENT)})
        return frozenset(
            {dep(kind, self.schema, "", self.role), dep("rbac_grants", self.schema, "")}
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("schema", self.schema, "")}
        if not self.revoke:
            deps.add(dep("schema_tables", self.schema, ""))
        if self.role != "PUBLIC":
            deps.add(dep("role", "", "", self.role))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.alter_default_privileges(
            self.schema,
            self.role,
            self.object_kind.value,
            tuple(p.value for p in self.privileges),
            revoke=self.revoke,
        )
        yield ctx.step(
            ddl,
            f"Alter default privileges in {self.schema} for {self.role}",
            lock_mode=LockMode.NONE,
            hazard_level=HazardLevel.BREAKING if self.revoke else HazardLevel.SAFE,
            retry_on_lock_timeout=False,
        )
