"""Table, sequence, and default-privilege RBAC migration operations."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import DdlAction, MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    RoleRef,
    TableRef,
    dep,
    resolve_op_target,
    resolve_role_ref,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate._plan._ops_rbac import (
    _SEQ_PRIVS,
    _TABLE_PRIVS,
    AlterDefaultPrivileges,
    PrivilegeInput,
    _normalize_privileges,
    _normalize_schema_name,
    _privs_sql,
)
from pgdorm.migrate.enums import (
    DependencyState,
    HazardLevel,
    LockMode,
    Privilege,
)
from pgdorm.model import ColBase
from pgdorm.query._internal import CompiledDdl

_COL_TABLE_PRIVS: frozenset[Privilege] = frozenset(
    {Privilege.SELECT, Privilege.INSERT, Privilege.UPDATE, Privilege.REFERENCES}
)


def _normalize_grant_columns(columns: Sequence[str | ColBase]) -> tuple[str, ...]:
    if not columns:
        return ()
    if isinstance(columns, (str, bytes, ColBase)) or not isinstance(columns, Sequence):
        raise TypeError("GrantTable/RevokeTable `columns` must be a sequence of column names/Cols")
    names: list[str] = []
    for c in columns:
        cname = c.name if isinstance(c, ColBase) else c.strip()
        if not cname:
            raise ValueError("GrantTable/RevokeTable `columns` entries must be non-empty")
        if cname not in names:
            names.append(cname)
    return tuple(sorted(names))


def _grant_step(
    op_kind: str,
    description: str,
    ddl: CompiledDdl,
    *,
    hazard_level: HazardLevel,
    target_schema: str,
    target_table: str | None = None,
) -> tuple[MigrationStep, ...]:
    return (
        MigrationStep(
            op_kind=op_kind,
            description=description,
            action=DdlAction(ddl=ddl),
            lock_mode=LockMode.NONE,
            hazard_level=hazard_level,
            transactional=True,
            retry_on_lock_timeout=False,
            target_table=target_table,
            target_schema=target_schema,
        ),
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantTable:
    """Grant table-level or column-level privileges."""

    op_kind: ClassVar[str] = "grant_table"
    table: str
    role: str
    privileges: tuple[Privilege, ...]
    columns: tuple[str, ...] = ()
    schema: str | None = None

    def __init__(
        self,
        *,
        table: TableRef,
        role: RoleRef,
        privileges: PrivilegeInput,
        columns: Sequence[str | ColBase] = (),
        schema: str | None = None,
    ) -> None:
        norm_cols = _normalize_grant_columns(columns)
        allowed = _COL_TABLE_PRIVS if norm_cols else _TABLE_PRIVS
        set_fields(
            self,
            table=resolve_table_ref(table),
            role=resolve_role_ref(role),
            privileges=_normalize_privileges(privileges, allowed=allowed, label="table"),
            columns=norm_cols,
            schema=schema,
        )

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.table:
            return f"{self.schema}.{self.table}"
        return self.table

    def _table_str(self) -> str:
        return self.target_table

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset(
            {
                dep("table_grant", sch, bare, self.role),
                dep("rbac_grants", sch, bare),
                dep("rbac_grants", sch, ""),
            }
        )

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        deps = {
            dep("table", sch, bare),
            dep("schema", sch, ""),
            dep("schema_tables", sch, ""),
        }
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
        del online, is_new_table
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        ddl = CompiledDdl.grant_table(
            sch,
            bare,
            self.role,
            tuple(p.value for p in self.privileges),
            columns=self.columns,
        )
        col_part = f" ({', '.join(self.columns)})" if self.columns else ""
        return _grant_step(
            self.op_kind,
            f"Grant {_privs_sql(self.privileges)}{col_part} on {bare} to {self.role}",
            ddl,
            hazard_level=HazardLevel.SAFE,
            target_table=self.table,
            target_schema=sch,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeTable:
    """Revoke table-level or column-level privileges."""

    op_kind: ClassVar[str] = "revoke_table"
    table: str
    role: str
    privileges: tuple[Privilege, ...]
    columns: tuple[str, ...] = ()
    schema: str | None = None

    def __init__(
        self,
        *,
        table: TableRef,
        role: RoleRef,
        privileges: PrivilegeInput,
        columns: Sequence[str | ColBase] = (),
        schema: str | None = None,
    ) -> None:
        norm_cols = _normalize_grant_columns(columns)
        allowed = _COL_TABLE_PRIVS if norm_cols else _TABLE_PRIVS
        set_fields(
            self,
            table=resolve_table_ref(table),
            role=resolve_role_ref(role),
            privileges=_normalize_privileges(privileges, allowed=allowed, label="table"),
            columns=norm_cols,
            schema=schema,
        )

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.table:
            return f"{self.schema}.{self.table}"
        return self.table

    def _table_str(self) -> str:
        return self.target_table

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="revoke_table",
                message=f"Revoking privileges on table '{self.table}' from '{self.role}'",
                table=self.table,
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset({dep("table_grant", sch, bare, self.role, DependencyState.ABSENT)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        deps = {dep("table", sch, bare)}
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
        del online, is_new_table
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        ddl = CompiledDdl.revoke_table(
            sch,
            bare,
            self.role,
            tuple(p.value for p in self.privileges),
            columns=self.columns,
        )
        col_part = f" ({', '.join(self.columns)})" if self.columns else ""
        return _grant_step(
            self.op_kind,
            f"Revoke {_privs_sql(self.privileges)}{col_part} on {bare} from {self.role}",
            ddl,
            hazard_level=HazardLevel.BREAKING,
            target_table=self.table,
            target_schema=sch,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchemaSequences:
    """Grant privileges on all sequences in a schema."""

    op_kind: ClassVar[str] = "grant_schema_sequences"
    schema: str
    role: str
    privileges: tuple[Privilege, ...]

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None:
        set_fields(
            self,
            schema=_normalize_schema_name(schema),
            role=resolve_role_ref(role),
            privileges=_normalize_privileges(privileges, allowed=_SEQ_PRIVS, label="sequences"),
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
                dep("schema_sequences_grant", self.schema, "", self.role),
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
        ddl = CompiledDdl.grant_schema_sequences(
            self.schema, self.role, tuple(p.value for p in self.privileges)
        )
        return _grant_step(
            self.op_kind,
            f"Grant {_privs_sql(self.privileges)} on sequences in {self.schema} to {self.role}",
            ddl,
            hazard_level=HazardLevel.SAFE,
            target_schema=self.schema,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchemaSequences:
    """Revoke privileges on all sequences in a schema."""

    op_kind: ClassVar[str] = "revoke_schema_sequences"
    schema: str
    role: str
    privileges: tuple[Privilege, ...]

    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None:
        set_fields(
            self,
            schema=_normalize_schema_name(schema),
            role=resolve_role_ref(role),
            privileges=_normalize_privileges(privileges, allowed=_SEQ_PRIVS, label="sequences"),
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="revoke_schema_sequences",
                message=(
                    f"Revoking sequence privileges in schema '{self.schema}' from '{self.role}'"
                ),
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset(
            {dep("schema_sequences_grant", self.schema, "", self.role, DependencyState.ABSENT)}
        )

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
        ddl = CompiledDdl.revoke_schema_sequences(
            self.schema, self.role, tuple(p.value for p in self.privileges)
        )
        return _grant_step(
            self.op_kind,
            f"Revoke {_privs_sql(self.privileges)} on sequences in {self.schema} from {self.role}",
            ddl,
            hazard_level=HazardLevel.BREAKING,
            target_schema=self.schema,
        )


__all__ = [
    "AlterDefaultPrivileges",
    "GrantSchemaSequences",
    "GrantTable",
    "RevokeSchemaSequences",
    "RevokeTable",
]
