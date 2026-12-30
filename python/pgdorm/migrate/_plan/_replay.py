"""Offline migration replay to `SchemaSnapshot`."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Protocol, runtime_checkable

from pgdorm.migrate._catalog import (
    GrantSnapshot,
    HasSchemaAttr,
    HasTableAttr,
    MigrationError,
    RoleSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    expand_privileges,
)
from pgdorm.migrate._plan._op_base import PlanOp, resolve_op_target
from pgdorm.migrate._plan._ops_columns import DropColumn, RenameColumn
from pgdorm.migrate._plan._ops_data import RunPython
from pgdorm.migrate._plan._ops_ext_coll import CreateCollation, CreateExtension, DropCollation
from pgdorm.migrate._plan._ops_maint import (
    AnalyzeTable,
    AttachPartition,
    CreatePartitions,
    ReindexIndex,
    RepackTable,
    SyncIdentitySequence,
)
from pgdorm.migrate._plan._ops_rbac import (
    AlterDefaultPrivileges,
    CreateRole,
    GrantRole,
    GrantSchema,
    RevokeRole,
    RevokeSchema,
    UnmanageRole,
)
from pgdorm.migrate._plan._ops_rbac_grants import (
    GrantSchemaSequences,
    GrantTable,
    RevokeSchemaSequences,
    RevokeTable,
)
from pgdorm.migrate._plan._ops_table import (
    CreateSchema,
    CreateTable,
    DropSchema,
    DropTable,
    RenameTable,
)
from pgdorm.migrate._plan._replay_table import (
    _TABLE_MUTATORS,
    _mutate_table,
    _rename_column_in_tbl,
)
from pgdorm.migrate.enums import DefaultPrivilegeObject, GrantTargetKind, Privilege


@runtime_checkable
class _HasOps(Protocol):
    ops: Sequence[PlanOp]


_NOOP_REPLAY_OPS: frozenset[type[PlanOp]] = frozenset(
    {
        AnalyzeTable,
        CreateCollation,
        CreatePartitions,
        DropCollation,
        ReindexIndex,
        RepackTable,
        RunPython,
        SyncIdentitySequence,
    }
)


class _ReplayState:
    def __init__(self, schema: str, base: SchemaSnapshot | None) -> None:
        self.schema = schema
        self.schemas: list[str] = list(base.schemas) if base else [schema]
        self.tables: dict[tuple[str, str], TableSnapshot] = {}
        self.attached_partitions: set[tuple[str, str]] = set()
        if base is not None:
            for key, tbl in base.tables.items():
                sch = tbl.schema or (key.split(".", 1)[0] if "." in key else base.schema)
                self.tables[(sch, tbl.name)] = tbl
        self.extensions: set[str] = set(base.extensions) if base else set()
        self.roles: dict[str, set[str]] = (
            {r.name: set(r.members) for r in base.roles} if base else {}
        )
        self.grants: dict[
            tuple[str, GrantTargetKind, str, str | None, tuple[str, ...]], set[Privilege]
        ] = {}
        if base is not None:
            for g in base.grants:
                self.grants.setdefault(
                    (g.role, g.target_kind, g.schema, g.table, g.columns), set()
                ).update(g.privileges)

    def _find_key(self, table_ref: str, explicit_schema: str | None = None) -> tuple[str, str]:
        sch, bare = resolve_op_target(table_ref, self.schema, explicit_schema=explicit_schema)
        if (sch, bare) in self.tables:
            return (sch, bare)
        for k in self.tables:
            if k[1] == bare and explicit_schema is None and "." not in table_ref:
                return k
        return (sch, bare)

    def _apply_create_schema(self, op: CreateSchema) -> None:
        if op.schema not in self.schemas:
            self.schemas.append(op.schema)

    def _apply_drop_schema(self, op: DropSchema) -> None:
        self.schemas = [s for s in self.schemas if s != op.schema]
        for k in [k for k in self.tables if k[0] == op.schema]:
            del self.tables[k]

    def _apply_create_extension(self, op: CreateExtension) -> None:
        self.extensions.add(op.name)

    def _apply_attach_partition(self, op: AttachPartition) -> None:
        parent_sch, _ = resolve_op_target(op.table, self.schema, explicit_schema=op.schema)
        part_sch = op.part_schema or parent_sch
        key = (part_sch, op.partition)
        self.tables.pop(key, None)
        self.attached_partitions.add(key)
        for gk in [
            gk
            for gk in self.grants
            if gk[1] is GrantTargetKind.TABLE and gk[2] == part_sch and gk[3] == op.partition
        ]:
            self.grants.pop(gk, None)

    def _apply_create_table(self, op: CreateTable) -> None:
        sch = op.table.schema or self.schema
        if sch not in self.schemas:
            self.schemas.append(sch)
        tbl_copy = replace(op.table, schema=sch)
        if op.defer_fks:
            deferred = set(op.defer_fks)
            tbl_copy = replace(
                tbl_copy,
                foreign_keys=tuple(fk for fk in tbl_copy.foreign_keys if fk.name not in deferred),
            )
        self.tables[(sch, op.table.name)] = tbl_copy

    def _apply_drop_table(self, op: DropTable) -> None:
        tkey = self._find_key(op.table, op.schema)
        self.tables.pop(tkey, None)
        for gk in [
            gk
            for gk in self.grants
            if gk[1] is GrantTargetKind.TABLE and gk[2] == tkey[0] and gk[3] == tkey[1]
        ]:
            del self.grants[gk]

    def _apply_rename_table(self, op: RenameTable) -> None:
        key = self._find_key(op.old_name, op.schema)
        tbl = self.tables.pop(key, None)
        if tbl is None:
            return
        self.tables[(key[0], op.new_name)] = replace(tbl, name=op.new_name)
        for other_k, other_tbl in list(self.tables.items()):
            new_fks = tuple(
                replace(fk, ref_table=op.new_name)
                if (fk.ref_schema or other_k[0]) == key[0] and fk.ref_table == key[1]
                else fk
                for fk in other_tbl.foreign_keys
            )
            if new_fks != other_tbl.foreign_keys:
                self.tables[other_k] = replace(other_tbl, foreign_keys=new_fks)
        for gk in [
            gk
            for gk in self.grants
            if gk[1] is GrantTargetKind.TABLE and gk[2] == key[0] and gk[3] == key[1]
        ]:
            privs = self.grants.pop(gk)
            self.grants.setdefault((gk[0], gk[1], gk[2], op.new_name, gk[4]), set()).update(privs)

    def _rename_column_grants(self, key: tuple[str, str], old_name: str, new_name: str) -> None:
        matching = [
            gk
            for gk in self.grants
            if gk[1] is GrantTargetKind.TABLE
            and gk[2] == key[0]
            and gk[3] == key[1]
            and old_name in gk[4]
        ]
        for gk in matching:
            privs = self.grants.pop(gk)
            new_cols = tuple(sorted(new_name if c == old_name else c for c in gk[4]))
            self.grants.setdefault((gk[0], gk[1], gk[2], gk[3], new_cols), set()).update(privs)

    def _apply_rename_column(self, op: RenameColumn) -> None:
        key = self._find_key(op.table, op.schema)
        tbl = self.tables.get(key)
        if tbl is None:
            return
        self.tables[key] = _rename_column_in_tbl(tbl, op.old_name, op.new_name)
        for other_k, other_tbl in list(self.tables.items()):
            if other_k == key:
                continue
            new_fks = tuple(
                replace(
                    fk,
                    ref_columns=tuple(
                        op.new_name if rc == op.old_name else rc for rc in fk.ref_columns
                    ),
                )
                if (fk.ref_schema or other_k[0]) == key[0] and fk.ref_table == key[1]
                else fk
                for fk in other_tbl.foreign_keys
            )
            if new_fks != other_tbl.foreign_keys:
                self.tables[other_k] = replace(other_tbl, foreign_keys=new_fks)
        self._rename_column_grants(key, op.old_name, op.new_name)

    def _apply_create_role(self, op: CreateRole) -> None:
        self.roles.setdefault(op.name, set())

    def _apply_unmanage_role(self, op: UnmanageRole) -> None:
        self.roles.pop(op.name, None)
        for members in self.roles.values():
            members.discard(op.name)

    def _apply_grant_role(self, op: GrantRole) -> None:
        self.roles.setdefault(op.role, set()).add(op.grantee)

    def _apply_revoke_role(self, op: RevokeRole) -> None:
        self.roles.setdefault(op.role, set()).discard(op.grantee)

    def _apply_grant_schema(self, op: GrantSchema) -> None:
        self._mut_grant(op.role, GrantTargetKind.SCHEMA, op.schema, None, op.privileges, False)

    def _apply_revoke_schema(self, op: RevokeSchema) -> None:
        self._mut_grant(op.role, GrantTargetKind.SCHEMA, op.schema, None, op.privileges, True)

    def _apply_grant_table(self, op: GrantTable) -> None:
        sch, bare = self._find_key(op.table, op.schema)
        self._mut_grant(
            op.role, GrantTargetKind.TABLE, sch, bare, op.privileges, False, columns=op.columns
        )

    def _apply_revoke_table(self, op: RevokeTable) -> None:
        sch, bare = self._find_key(op.table, op.schema)
        self._mut_grant(
            op.role, GrantTargetKind.TABLE, sch, bare, op.privileges, True, columns=op.columns
        )

    def _apply_grant_schema_sequences(self, op: GrantSchemaSequences) -> None:
        self._mut_grant(op.role, GrantTargetKind.SEQUENCES, op.schema, None, op.privileges, False)

    def _apply_revoke_schema_sequences(self, op: RevokeSchemaSequences) -> None:
        self._mut_grant(op.role, GrantTargetKind.SEQUENCES, op.schema, None, op.privileges, True)

    def _apply_alter_default_privileges(self, op: AlterDefaultPrivileges) -> None:
        kind = (
            GrantTargetKind.DEFAULT_TABLES
            if op.object_kind is DefaultPrivilegeObject.TABLES
            else GrantTargetKind.DEFAULT_SEQUENCES
        )
        self._mut_grant(op.role, kind, op.schema, None, op.privileges, op.revoke)

    def apply(self, op: PlanOp) -> None:
        op_type = type(op)
        if (applier := _STATE_APPLIERS.get(op_type)) is not None:
            applier(self, op)
            return
        if op_type in _TABLE_MUTATORS:
            self._apply_table_op(op)

    def _mut_grant(
        self,
        role: str,
        kind: GrantTargetKind,
        schema: str,
        table: str | None,
        privs: tuple[Privilege, ...],
        revoke: bool,
        *,
        columns: tuple[str, ...] = (),
    ) -> None:
        key = (role, kind, schema, table, columns)
        expanded = expand_privileges(kind, privs)
        cur = self.grants.setdefault(key, set())
        if revoke:
            cur.difference_update(expanded)
            if not cur:
                self.grants.pop(key, None)
        else:
            cur.update(expanded)

    def _is_attached_partition(
        self, key: tuple[str, str], tbl_ref: str, exp_sch: str | None
    ) -> bool:
        if key in self.attached_partitions:
            return True
        return (
            exp_sch is None
            and "." not in tbl_ref
            and any(k[1] == key[1] for k in self.attached_partitions)
        )

    def _apply_table_op(self, op: PlanOp) -> None:
        assert isinstance(op, HasTableAttr)
        tbl_ref = str(op.table)
        exp_sch = (
            op.schema if isinstance(op, HasSchemaAttr) and isinstance(op.schema, str) else None
        )
        key = self._find_key(tbl_ref, exp_sch)
        tbl = self.tables.get(key)
        if tbl is None:
            if op.op_kind in ("drop_index", "drop_policy") or (
                op.op_kind == "drop_constraint"
                and self._is_attached_partition(key, tbl_ref, exp_sch)
            ):
                return
            raise MigrationError(f"Cannot replay {op.op_kind}: unknown table '{op.table}'")
        self.tables[key] = _mutate_table(tbl, op)
        if isinstance(op, DropColumn):
            for gk in [
                gk
                for gk in self.grants
                if gk[1] is GrantTargetKind.TABLE
                and gk[2] == key[0]
                and gk[3] == key[1]
                and op.column in gk[4]
            ]:
                privs = self.grants.pop(gk)
                rem_cols = tuple(c for c in gk[4] if c != op.column)
                if rem_cols:
                    self.grants.setdefault((gk[0], gk[1], gk[2], gk[3], rem_cols), set()).update(
                        privs
                    )

    def to_snapshot(self) -> SchemaSnapshot:
        multi = len(set(self.schemas) | {s for s, _ in self.tables}) > 1
        table_dict = {
            (f"{sch}.{name}" if multi else name): tbl
            for (sch, name), tbl in sorted(self.tables.items())
        }
        roles = tuple(
            RoleSnapshot(name=n, members=tuple(sorted(m))) for n, m in sorted(self.roles.items())
        )
        grants = tuple(
            GrantSnapshot(
                role=role,
                target_kind=kind,
                schema=sch,
                table=tbl,
                columns=cols,
                privileges=tuple(sorted(privs, key=lambda p: p.value)),
            )
            for (role, kind, sch, tbl, cols), privs in sorted(
                self.grants.items(),
                key=lambda kv: (kv[0][2], kv[0][1].value, kv[0][3] or "", kv[0][4], kv[0][0]),
            )
            if privs
        )
        return SchemaSnapshot(
            schema=self.schema,
            schemas=tuple(self.schemas),
            tables=table_dict,
            extensions=tuple(sorted(self.extensions)),
            roles=roles,
            grants=grants,
        )


_STATE_APPLIERS: dict[type[PlanOp], Callable[..., None]] = {
    CreateSchema: _ReplayState._apply_create_schema,
    DropSchema: _ReplayState._apply_drop_schema,
    CreateExtension: _ReplayState._apply_create_extension,
    AttachPartition: _ReplayState._apply_attach_partition,
    CreateTable: _ReplayState._apply_create_table,
    DropTable: _ReplayState._apply_drop_table,
    RenameTable: _ReplayState._apply_rename_table,
    RenameColumn: _ReplayState._apply_rename_column,
    CreateRole: _ReplayState._apply_create_role,
    UnmanageRole: _ReplayState._apply_unmanage_role,
    GrantRole: _ReplayState._apply_grant_role,
    RevokeRole: _ReplayState._apply_revoke_role,
    GrantSchema: _ReplayState._apply_grant_schema,
    RevokeSchema: _ReplayState._apply_revoke_schema,
    GrantTable: _ReplayState._apply_grant_table,
    RevokeTable: _ReplayState._apply_revoke_table,
    GrantSchemaSequences: _ReplayState._apply_grant_schema_sequences,
    RevokeSchemaSequences: _ReplayState._apply_revoke_schema_sequences,
    AlterDefaultPrivileges: _ReplayState._apply_alter_default_privileges,
}


def replay_migrations_to_snapshot(
    migrations: Sequence[object],
    *,
    schema: str = "public",
    schemas: Sequence[str] | None = None,
    base_snapshot: SchemaSnapshot | None = None,
) -> SchemaSnapshot:
    """Replay a sequence of `Migration` objects offline into a resulting `SchemaSnapshot`."""
    state = _ReplayState(schema, base_snapshot)
    if schemas:
        for s in schemas:
            if s not in state.schemas:
                state.schemas.append(s)
    for mig in migrations:
        ops: Sequence[PlanOp] = mig.ops if isinstance(mig, _HasOps) else ()
        for op in ops:
            state.apply(op)
    return state.to_snapshot()
