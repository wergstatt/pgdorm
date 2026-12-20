"""Declarative RBAC schema, table, sequence, and default privilege migration operations."""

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
from pgdorm.migrate._plan._ops_rbac_roles import (
    SCHEMA_PRIVS,
    SEQUENCE_PRIVS,
    TABLE_PRIVS,
    PrivInput,
    RoleRef,
    normalize_object_kind,
    normalize_privs,
    normalize_schema_name,
    priv_list,
    resolve_role_ref,
    role_dep,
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
        object.__setattr__(self, "schema", normalize_schema_name(schema))
        object.__setattr__(self, "role", resolve_role_ref(role))
        object.__setattr__(
            self,
            "privileges",
            normalize_privs(privileges, allowed=self._allowed, label=self._label),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self._revoke:
            return ()
        role = as_str(self.role)
        privs = ", ".join(priv_list(self.privileges))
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
        reqs = {dep("schema", self.schema, ""), *role_dep(as_str(self.role))}
        if not self._revoke:
            reqs.add(dep("schema_tables", self.schema, ""))
        return frozenset(reqs)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role = as_str(self.role)
        privs = priv_list(self.privileges)
        verb, prep = ("Revoke", "from") if self._revoke else ("Grant", "to")
        lvl = HazardLevel.BREAKING if self._revoke else HazardLevel.SAFE
        ddl = self._ddl_fn(self.schema, role, privs)
        desc = f"{verb} {', '.join(privs)} on {self._obj_noun} {self.schema} {prep} {role}"
        return (self._step(ddl, desc, lock=LockMode.NONE, hazard=lvl),)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchema(_SchemaPrivOp):
    """Grant schema privileges (`USAGE`, `CREATE`) to a role."""

    op_kind: ClassVar[str] = "grant_schema"
    _allowed: ClassVar[frozenset[Privilege]] = SCHEMA_PRIVS
    _label: ClassVar[str] = "schema"
    _dep_kind: ClassVar[str] = "schema_grant"
    _obj_noun: ClassVar[str] = "schema"
    _revoke: ClassVar[bool] = False
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.grant_schema
    )

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivInput) -> None:
        super().__init__(schema=schema, role=role, privileges=privileges)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchema(_SchemaPrivOp):
    """Revoke schema privileges (`USAGE`, `CREATE`) from a role."""

    op_kind: ClassVar[str] = "revoke_schema"
    _allowed: ClassVar[frozenset[Privilege]] = SCHEMA_PRIVS
    _label: ClassVar[str] = "schema"
    _dep_kind: ClassVar[str] = "schema_grant"
    _obj_noun: ClassVar[str] = "schema"
    _revoke: ClassVar[bool] = True
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.revoke_schema
    )

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivInput) -> None:
        super().__init__(schema=schema, role=role, privileges=privileges)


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
            self, "schema", normalize_schema_name(schema) if schema is not None else None
        )
        object.__setattr__(self, "role", resolve_role_ref(role))
        object.__setattr__(
            self,
            "privileges",
            normalize_privs(privileges, allowed=TABLE_PRIVS, label="table"),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self._revoke:
            return ()
        tname, role = self._table_str(), as_str(self.role)
        privs = ", ".join(priv_list(self.privileges))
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
        reqs = {dep("table", eff, bare), *role_dep(as_str(self.role))}
        if not self._revoke:
            reqs.add(dep("schema", eff, ""))
            reqs.add(dep("schema_tables", eff, ""))
        return frozenset(reqs)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        role = as_str(self.role)
        privs = priv_list(self.privileges)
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

    def __init__(
        self,
        *,
        table: TableRef,
        role: RoleRef,
        privileges: PrivInput,
        schema: str | None = None,
    ) -> None:
        super().__init__(table=table, role=role, privileges=privileges, schema=schema)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeTable(_TablePrivOp):
    """Revoke DML/DDL privileges on a table from a role."""

    op_kind: ClassVar[str] = "revoke_table"
    _revoke: ClassVar[bool] = True
    _ddl_fn: ClassVar[Callable[[str, str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.revoke_table
    )

    def __init__(
        self,
        *,
        table: TableRef,
        role: RoleRef,
        privileges: PrivInput,
        schema: str | None = None,
    ) -> None:
        super().__init__(table=table, role=role, privileges=privileges, schema=schema)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchemaSequences(_SchemaPrivOp):
    """Grant privileges on all sequences in a schema to a role."""

    op_kind: ClassVar[str] = "grant_schema_sequences"
    _allowed: ClassVar[frozenset[Privilege]] = SEQUENCE_PRIVS
    _label: ClassVar[str] = "sequences"
    _dep_kind: ClassVar[str] = "schema_sequences_grant"
    _obj_noun: ClassVar[str] = "sequences in schema"
    _revoke: ClassVar[bool] = False
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.grant_schema_sequences
    )

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivInput) -> None:
        super().__init__(schema=schema, role=role, privileges=privileges)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchemaSequences(_SchemaPrivOp):
    """Revoke privileges on all sequences in a schema from a role."""

    op_kind: ClassVar[str] = "revoke_schema_sequences"
    _allowed: ClassVar[frozenset[Privilege]] = SEQUENCE_PRIVS
    _label: ClassVar[str] = "sequences"
    _dep_kind: ClassVar[str] = "schema_sequences_grant"
    _obj_noun: ClassVar[str] = "sequences in schema"
    _revoke: ClassVar[bool] = True
    _hazard_suffix: ClassVar[str] = "restricts sequence access."
    _ddl_fn: ClassVar[Callable[[str, str, list[str]], RustCompiledDdl]] = (
        RustCompiledDdl.revoke_schema_sequences
    )

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivInput) -> None:
        super().__init__(schema=schema, role=role, privileges=privileges)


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
        object.__setattr__(self, "schema", normalize_schema_name(schema))
        object.__setattr__(self, "role", resolve_role_ref(role))
        kind = normalize_object_kind(object_kind)
        allowed = TABLE_PRIVS if kind is DefaultPrivilegeObject.TABLES else SEQUENCE_PRIVS
        label = "table" if kind is DefaultPrivilegeObject.TABLES else "sequences"
        object.__setattr__(self, "object_kind", kind)
        object.__setattr__(
            self,
            "privileges",
            normalize_privs(privileges, allowed=allowed, label=label),
        )
        object.__setattr__(self, "revoke", revoke)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self.revoke:
            return ()
        role, kind = as_str(self.role), as_str(self.object_kind)
        privs = ", ".join(priv_list(self.privileges))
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
        reqs = {dep("schema", self.schema, ""), *role_dep(as_str(self.role))}
        if not self.revoke:
            reqs.add(dep("schema_tables", self.schema, ""))
        return frozenset(reqs)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        del ctx
        role, kind = as_str(self.role), as_str(self.object_kind)
        privs = priv_list(self.privileges)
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
