"""Default-privilege RBAC migration operation (`AlterDefaultPrivileges`)."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import DdlAction, MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    RoleRef,
    dep,
    resolve_role_ref,
    set_fields,
)
from pgdorm.migrate._plan._ops_rbac import (
    _SEQ_PRIVS,
    _TABLE_PRIVS,
    PrivilegeInput,
    _normalize_privileges,
    _normalize_schema_name,
)
from pgdorm.migrate.enums import (
    DefaultPrivilegeObject,
    DependencyState,
    HazardLevel,
    LockMode,
    Privilege,
)
from pgdorm.query._internal import CompiledDdl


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
