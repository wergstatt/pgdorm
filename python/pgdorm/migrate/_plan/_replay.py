"""Offline migration replay to `SchemaSnapshot`."""

from collections.abc import Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    GrantSnapshot,
    MigrationError,
    RoleSnapshot,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._op_base import PlanOp, resolve_op_target
from pgdorm.migrate._plan._ops_columns import RenameColumn
from pgdorm.migrate._plan._ops_ext_coll import CreateExtension
from pgdorm.migrate._plan._ops_rbac import (
    CreateRole,
    GrantRole,
    GrantSchema,
    RevokeRole,
    RevokeSchema,
)
from pgdorm.migrate._plan._ops_rbac_grants import (
    AlterDefaultPrivileges,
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
from pgdorm.migrate._plan._replay_table import _mutate_table, _rename_column_in_tbl
from pgdorm.migrate.enums import DefaultPrivilegeObject, GrantTargetKind, Privilege

_TABLE_ALL: tuple[Privilege, ...] = (
    Privilege.SELECT,
    Privilege.INSERT,
    Privilege.UPDATE,
    Privilege.DELETE,
    Privilege.TRUNCATE,
    Privilege.REFERENCES,
    Privilege.TRIGGER,
)
_SEQ_ALL: tuple[Privilege, ...] = (Privilege.USAGE, Privilege.SELECT, Privilege.UPDATE)
_SCHEMA_ALL: tuple[Privilege, ...] = (Privilege.USAGE, Privilege.CREATE)
_NOOP_TABLE_OPS: frozenset[str] = frozenset(
    {
        "create_partitions",
        "analyze_table",
        "repack_table",
        "create_append_only_trigger",
        "drop_append_only_trigger",
    }
)


def _expand_replay_privs(kind: GrantTargetKind, privs: tuple[Privilege, ...]) -> set[Privilege]:
    out: set[Privilege] = set()
    for p in privs:
        if p is not Privilege.ALL:
            out.add(p)
        elif kind in (GrantTargetKind.TABLE, GrantTargetKind.DEFAULT_TABLES):
            out.update(_TABLE_ALL)
        elif kind in (GrantTargetKind.SEQUENCES, GrantTargetKind.DEFAULT_SEQUENCES):
            out.update(_SEQ_ALL)
        else:
            out.update(_SCHEMA_ALL)
    return out


class _ReplayState:
    def __init__(self, schema: str, base: SchemaSnapshot | None) -> None:
        self.schema = schema
        self.schemas: list[str] = list(base.schemas) if base else [schema]
        self.tables: dict[tuple[str, str], TableSnapshot] = {}
        if base is not None:
            for key, tbl in base.tables.items():
                sch = tbl.schema or (key.split(".", 1)[0] if "." in key else base.schema)
                self.tables[(sch, tbl.name)] = tbl
        self.extensions: set[str] = set(base.extensions) if base else set()
        self.roles: dict[str, set[str]] = (
            {r.name: set(r.members) for r in base.roles} if base else {}
        )
        self.grants: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]] = {}
        if base is not None:
            for g in base.grants:
                self.grants.setdefault((g.role, g.target_kind, g.schema, g.table), set()).update(
                    g.privileges
                )

    def _find_key(self, table_ref: str, explicit_schema: str | None = None) -> tuple[str, str]:
        sch, bare = resolve_op_target(table_ref, self.schema, explicit_schema=explicit_schema)
        if (sch, bare) in self.tables:
            return (sch, bare)
        for k in self.tables:
            if k[1] == bare and explicit_schema is None and "." not in table_ref:
                return k
        return (sch, bare)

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
            self.grants.setdefault((gk[0], gk[1], gk[2], op.new_name), set()).update(privs)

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

    def _apply_schema_or_lifecycle(self, op: PlanOp) -> bool:
        if isinstance(op, CreateSchema):
            if op.schema not in self.schemas:
                self.schemas.append(op.schema)
            return True
        if isinstance(op, DropSchema):
            self.schemas = [s for s in self.schemas if s != op.schema]
            for k in [k for k in self.tables if k[0] == op.schema]:
                del self.tables[k]
            return True
        if isinstance(op, CreateExtension):
            self.extensions.add(op.name)
            return True
        if isinstance(op, CreateTable):
            self._apply_create_table(op)
            return True
        if isinstance(op, DropTable):
            self._apply_drop_table(op)
            return True
        return False

    def apply(self, op: PlanOp) -> None:
        if self._apply_schema_or_lifecycle(op):
            return
        if isinstance(op, RenameTable):
            self._apply_rename_table(op)
        elif isinstance(op, RenameColumn):
            self._apply_rename_column(op)
        elif not self._apply_rbac(op):
            self._apply_table_op(op)

    def _apply_role_op(self, op: PlanOp) -> bool:
        if isinstance(op, CreateRole):
            self.roles.setdefault(op.name, set())
            return True
        if isinstance(op, GrantRole):
            self.roles.setdefault(op.role, set()).add(op.grantee)
            return True
        if isinstance(op, RevokeRole):
            self.roles.setdefault(op.role, set()).discard(op.grantee)
            return True
        return False

    def _apply_rbac(self, op: PlanOp) -> bool:
        if self._apply_role_op(op):
            return True
        if isinstance(op, (GrantSchema, RevokeSchema)):
            self._mut_grant(
                op.role,
                GrantTargetKind.SCHEMA,
                op.schema,
                None,
                op.privileges,
                isinstance(op, RevokeSchema),
            )
            return True
        if isinstance(op, (GrantTable, RevokeTable)):
            sch, bare = self._find_key(op.table, op.schema)
            self._mut_grant(
                op.role,
                GrantTargetKind.TABLE,
                sch,
                bare,
                op.privileges,
                isinstance(op, RevokeTable),
            )
            return True
        if isinstance(op, (GrantSchemaSequences, RevokeSchemaSequences)):
            self._mut_grant(
                op.role,
                GrantTargetKind.SEQUENCES,
                op.schema,
                None,
                op.privileges,
                isinstance(op, RevokeSchemaSequences),
            )
            return True
        if isinstance(op, AlterDefaultPrivileges):
            kind = (
                GrantTargetKind.DEFAULT_TABLES
                if op.object_kind is DefaultPrivilegeObject.TABLES
                else GrantTargetKind.DEFAULT_SEQUENCES
            )
            self._mut_grant(op.role, kind, op.schema, None, op.privileges, op.revoke)
            return True
        return False

    def _mut_grant(
        self,
        role: str,
        kind: GrantTargetKind,
        schema: str,
        table: str | None,
        privs: tuple[Privilege, ...],
        revoke: bool,
    ) -> None:
        key = (role, kind, schema, table)
        expanded = _expand_replay_privs(kind, privs)
        cur = self.grants.setdefault(key, set())
        if revoke:
            cur.difference_update(expanded)
            if not cur:
                self.grants.pop(key, None)
        else:
            cur.update(expanded)

    def _apply_table_op(self, op: PlanOp) -> None:
        tbl_ref = getattr(op, "table", None)
        if not isinstance(tbl_ref, str) or op.op_kind in _NOOP_TABLE_OPS:
            return
        exp_sch = getattr(op, "schema", None)
        key = self._find_key(tbl_ref, exp_sch if isinstance(exp_sch, str) else None)
        tbl = self.tables.get(key)
        if tbl is None:
            if op.op_kind in ("drop_index", "drop_policy"):
                return
            raise MigrationError(f"Cannot replay {op.op_kind}: unknown table '{tbl_ref}'")
        self.tables[key] = _mutate_table(tbl, op)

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
                privileges=tuple(sorted(privs, key=lambda p: p.value)),
            )
            for (role, kind, sch, tbl), privs in sorted(
                self.grants.items(),
                key=lambda kv: (kv[0][2], kv[0][1].value, kv[0][3] or "", kv[0][0]),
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
        ops: Sequence[PlanOp] = getattr(mig, "ops", ())
        for op in ops:
            state.apply(op)
    return state.to_snapshot()


__all__ = ["replay_migrations_to_snapshot"]
