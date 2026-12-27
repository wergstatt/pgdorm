"""Declarative RBAC migration operations (roles, memberships, schema grants)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import (
    DdlAction,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    RoleRef,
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


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreateRole:
    """Create a NOLOGIN NOBYPASSRLS role."""

    op_kind: ClassVar[str] = "create_role"
    name: str

    def __init__(self, *, name: RoleRef) -> None:
        set_fields(self, name=resolve_role_ref(name, allow_public=False))

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.name)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset({dep("role", "", "", self.name), dep("cluster_roles", "", "")})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset()

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        ddl = CompiledDdl.create_role(self.name, login=False, bypassrls=False)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Create role {self.name}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantRole:
    """Grant role membership (`GRANT <role> TO <grantee>`)."""

    op_kind: ClassVar[str] = "grant_role"
    role: str
    grantee: str

    def __init__(self, *, role: RoleRef, grantee: RoleRef) -> None:
        gr = resolve_role_ref(grantee, allow_public=True)
        if gr == "PUBLIC":
            raise ValueError("GrantRole grantee cannot be the pseudo-role PUBLIC")
        set_fields(self, role=resolve_role_ref(role, allow_public=False), grantee=gr)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset({dep("role_grant", "", self.grantee, self.role)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset({dep("role", "", "", self.role), dep("role", "", "", self.grantee)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        ddl = CompiledDdl.grant_role(self.role, self.grantee)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Grant role {self.role} to {self.grantee}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeRole:
    """Revoke role membership (`REVOKE <role> FROM <grantee>`)."""

    op_kind: ClassVar[str] = "revoke_role"
    role: str
    grantee: str

    def __init__(self, *, role: RoleRef, grantee: RoleRef) -> None:
        gr = resolve_role_ref(grantee, allow_public=True)
        if gr == "PUBLIC":
            raise ValueError("RevokeRole grantee cannot be the pseudo-role PUBLIC")
        set_fields(self, role=resolve_role_ref(role, allow_public=False), grantee=gr)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="revoke_role",
                message=f"Revoking role '{self.role}' from '{self.grantee}' removes privileges",
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset({dep("role_grant", "", self.grantee, self.role, DependencyState.ABSENT)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset({dep("role", "", "", self.role), dep("role", "", "", self.grantee)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        ddl = CompiledDdl.revoke_role(self.role, self.grantee)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Revoke role {self.role} from {self.grantee}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=False,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchema:
    """Grant schema-level privileges (`GRANT USAGE, CREATE ON SCHEMA ... TO ...`)."""

    op_kind: ClassVar[str] = "grant_schema"
    schema: str
    role: str
    privileges: tuple[Privilege, ...]

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None:
        set_fields(
            self,
            schema=_normalize_schema_name(schema),
            role=resolve_role_ref(role),
            privileges=_normalize_privileges(privileges, allowed=_SCHEMA_PRIVS, label="schema"),
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset(
            {
                dep("schema_grant", self.schema, "", self.role),
                dep("rbac_grants", self.schema, ""),
            }
        )

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        deps = {dep("schema", self.schema, ""), dep("schema_tables", self.schema, "")}
        if self.role != "PUBLIC":
            deps.add(dep("role", "", "", self.role))
        return frozenset(deps)

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        ddl = CompiledDdl.grant_schema(
            self.schema, self.role, tuple(p.value for p in self.privileges)
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=(
                    f"Grant {_privs_sql(self.privileges)} on schema {self.schema} to {self.role}"
                ),
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                target_schema=self.schema,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchema:
    """Revoke schema-level privileges."""

    op_kind: ClassVar[str] = "revoke_schema"
    schema: str
    role: str
    privileges: tuple[Privilege, ...]

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None:
        set_fields(
            self,
            schema=_normalize_schema_name(schema),
            role=resolve_role_ref(role),
            privileges=_normalize_privileges(privileges, allowed=_SCHEMA_PRIVS, label="schema"),
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="revoke_schema",
                message=f"Revoking privileges on schema '{self.schema}' from '{self.role}'",
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset({dep("schema_grant", self.schema, "", self.role, DependencyState.ABSENT)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        deps = {dep("schema", self.schema, "")}
        if self.role != "PUBLIC":
            deps.add(dep("role", "", "", self.role))
        return frozenset(deps)

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        ddl = CompiledDdl.revoke_schema(
            self.schema, self.role, tuple(p.value for p in self.privileges)
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=(
                    f"Revoke {_privs_sql(self.privileges)} on schema {self.schema} from {self.role}"
                ),
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=False,
                target_schema=self.schema,
            ),
        )


def _coerce_default_priv_obj(raw: object) -> DefaultPrivilegeObject:
    if isinstance(raw, DefaultPrivilegeObject):
        return raw
    try:
        return DefaultPrivilegeObject(str(raw).strip().upper())
    except ValueError as exc:
        raise ValueError(f"Invalid object_kind: {raw!r}") from exc


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterDefaultPrivileges:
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

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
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

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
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

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        deps = {dep("schema", self.schema, "")}
        if not self.revoke:
            deps.add(dep("schema_tables", self.schema, ""))
        if self.role != "PUBLIC":
            deps.add(dep("role", "", "", self.role))
        return frozenset(deps)

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        ddl = CompiledDdl.alter_default_privileges(
            self.schema,
            self.role,
            self.object_kind.value,
            tuple(p.value for p in self.privileges),
            revoke=self.revoke,
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Alter default privileges in {self.schema} for {self.role}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.BREAKING if self.revoke else HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                target_schema=self.schema,
            ),
        )
