"""Table, sequence, and default-privilege RBAC migration operations."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    RoleRef,
    TableRef,
    _TableOp,
    dep,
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
    _privs_sql,
    _SchemaPrivDdlFn,
    _SchemaPrivOp,
)
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode, Privilege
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


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class _TablePrivOp(_TableOp):
    """Shared specification for `GrantTable` and `RevokeTable`."""

    _is_revoke: ClassVar[bool]
    role: str
    privileges: tuple[Privilege, ...]
    columns: tuple[str, ...] = field(default=(), metadata={"omit_default": True})
    schema: str | None = field(default=None, metadata={"omit_default": True})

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

    def _explicit_schema(self) -> str | None:
        return self.schema

    def _table_str(self) -> str:
        return self.target_table

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if not self._is_revoke:
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="revoke_table",
                message=f"Revoking privileges on table '{self.table}' from '{self.role}'",
                table=self.table,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        if self._is_revoke:
            return frozenset(
                {dep("table_grant", ctx.schema, ctx.table, self.role, DependencyState.ABSENT)}
            )
        return frozenset(
            {
                dep("table_grant", ctx.schema, ctx.table, self.role),
                dep("rbac_grants", ctx.schema, ctx.table),
                dep("rbac_grants", ctx.schema, ""),
            }
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("table", ctx.schema, ctx.table)}
        if not self._is_revoke:
            deps.update({dep("schema", ctx.schema, ""), dep("schema_tables", ctx.schema, "")})
        if self.role != "PUBLIC":
            deps.add(dep("role", "", "", self.role))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        priv_vals = tuple(p.value for p in self.privileges)
        col_part = f" ({', '.join(self.columns)})" if self.columns else ""
        if self._is_revoke:
            ddl = CompiledDdl.revoke_table(
                ctx.schema, ctx.table, self.role, priv_vals, columns=self.columns
            )
            desc = f"Revoke {_privs_sql(self.privileges)}{col_part} on {ctx.table} from {self.role}"
            hz = HazardLevel.BREAKING
        else:
            ddl = CompiledDdl.grant_table(
                ctx.schema, ctx.table, self.role, priv_vals, columns=self.columns
            )
            desc = f"Grant {_privs_sql(self.privileges)}{col_part} on {ctx.table} to {self.role}"
            hz = HazardLevel.SAFE
        yield ctx.step(
            ddl, desc, lock_mode=LockMode.NONE, hazard_level=hz, retry_on_lock_timeout=False
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantTable(_TablePrivOp):
    """Grant table-level or column-level privileges."""

    op_kind: ClassVar[str] = "grant_table"
    _is_revoke: ClassVar[bool] = False


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeTable(_TablePrivOp):
    """Revoke table-level or column-level privileges."""

    op_kind: ClassVar[str] = "revoke_table"
    _is_revoke: ClassVar[bool] = True


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchemaSequences(_SchemaPrivOp):
    """Grant privileges on all sequences in a schema."""

    op_kind: ClassVar[str] = "grant_schema_sequences"
    _is_revoke: ClassVar[bool] = False
    _allowed_privs: ClassVar[frozenset[Privilege]] = _SEQ_PRIVS
    _priv_label: ClassVar[str] = "sequences"
    _dep_kind: ClassVar[str] = "schema_sequences_grant"
    _target_desc: ClassVar[str] = "sequences in"
    _hazard_noun: ClassVar[str] = "sequence privileges in schema"
    _ddl_fn: ClassVar[_SchemaPrivDdlFn] = CompiledDdl.grant_schema_sequences


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchemaSequences(_SchemaPrivOp):
    """Revoke privileges on all sequences in a schema."""

    op_kind: ClassVar[str] = "revoke_schema_sequences"
    _is_revoke: ClassVar[bool] = True
    _allowed_privs: ClassVar[frozenset[Privilege]] = _SEQ_PRIVS
    _priv_label: ClassVar[str] = "sequences"
    _dep_kind: ClassVar[str] = "schema_sequences_grant"
    _target_desc: ClassVar[str] = "sequences in"
    _hazard_noun: ClassVar[str] = "sequence privileges in schema"
    _ddl_fn: ClassVar[_SchemaPrivDdlFn] = CompiledDdl.revoke_schema_sequences


__all__ = [
    "AlterDefaultPrivileges",
    "GrantSchemaSequences",
    "GrantTable",
    "RevokeSchemaSequences",
    "RevokeTable",
]
