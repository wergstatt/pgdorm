"""RBAC role and declarative grant extraction from Python model definitions."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from pgdorm.migrate._catalog._snap_schema import GrantSnapshot, RoleSnapshot
from pgdorm.migrate.enums import GrantTargetKind, Privilege
from pgdorm.model import Grant, Role, SchemaLintError, TableInfo

_ALL_TABLE_PRIVS: tuple[Privilege, ...] = (
    Privilege.DELETE,
    Privilege.INSERT,
    Privilege.REFERENCES,
    Privilege.SELECT,
    Privilege.TRIGGER,
    Privilege.TRUNCATE,
    Privilege.UPDATE,
)
_ALL_SEQ_PRIVS: tuple[Privilege, ...] = (Privilege.SELECT, Privilege.UPDATE, Privilege.USAGE)
_ALL_SCHEMA_PRIVS: tuple[Privilege, ...] = (Privilege.CREATE, Privilege.USAGE)


@runtime_checkable
class _Named(Protocol):
    @property
    def name(self) -> str: ...


@runtime_checkable
class _RoleGrantProto(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def schema_name(self) -> str: ...
    @property
    def privileges(self) -> Sequence[Privilege]: ...


def _obj_name(val: object) -> str:
    return val.name if isinstance(val, _Named) else str(val)


def _grant_to_snapshot(g: object, default_schema: str) -> GrantSnapshot | None:
    if not isinstance(g, GrantSnapshot):
        return None
    return GrantSnapshot(
        role=g.role,
        target_kind=g.target_kind,
        schema=g.schema or default_schema,
        table=g.table,
        privileges=g.privileges,
    )


def _expand_privs(kind: str, raw: Sequence[object]) -> tuple[Privilege, ...]:
    out: set[Privilege] = set()
    for p in raw:
        pv = p if isinstance(p, Privilege) else Privilege(str(p).upper())
        if pv is Privilege.ALL:
            if kind in ("table", "tables"):
                out.update(_ALL_TABLE_PRIVS)
            elif kind == "sequences":
                out.update(_ALL_SEQ_PRIVS)
            else:
                out.update(_ALL_SCHEMA_PRIVS)
        else:
            out.add(pv)
    return tuple(sorted(out, key=lambda x: x.value))


def _schema_has_identity(tables: Sequence[type], sch: str, default_schema: str) -> bool:
    for cls in tables:
        meta = TableInfo.try_of(cls)
        if meta is None or (meta.schema or default_schema) != sch:
            continue
        if any(col.identity for col in meta.columns.values()):
            return True
    return False


def _seq_privs_for_grant(raw_privs: Sequence[object]) -> tuple[Privilege, ...]:
    for p in raw_privs:
        pv = p if isinstance(p, Privilege) else Privilege(str(p).upper())
        if pv is Privilege.ALL:
            return _ALL_SEQ_PRIVS
    return (Privilege.SELECT, Privilege.USAGE)


def _expand_schema_grant(
    rname: str,
    g: Grant,
    *,
    sch: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
    has_ident: bool,
) -> list[GrantSnapshot]:
    out = [
        GrantSnapshot(role=rname, target_kind=GrantTargetKind.SCHEMA, schema=sch, privileges=privs)
    ]
    if g.include_sequences and has_ident:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SEQUENCES,
                schema=sch,
                privileges=seq_privs,
            )
        )
    return out


def _expand_single_table_grant(
    rname: str,
    g: Grant,
    *,
    sch: str,
    tname: str,
    privs: tuple[Privilege, ...],
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    if g.include_schema:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SCHEMA,
                schema=sch,
                privileges=(Privilege.USAGE,),
            )
        )
    out.append(
        GrantSnapshot(
            role=rname,
            target_kind=GrantTargetKind.TABLE,
            schema=sch,
            table=tname,
            privileges=privs,
        )
    )
    return out


def _expand_default_priv_grants(
    rname: str,
    g: Grant,
    *,
    sch: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
) -> list[GrantSnapshot]:
    if not g.default_privileges:
        return []
    out = [
        GrantSnapshot(
            role=rname,
            target_kind=GrantTargetKind.DEFAULT_TABLES,
            schema=sch,
            privileges=privs,
        )
    ]
    if g.include_sequences:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.DEFAULT_SEQUENCES,
                schema=sch,
                privileges=seq_privs,
            )
        )
    return out


def _expand_tables_grant(
    rname: str,
    g: Grant,
    tables: Sequence[type],
    *,
    sch: str,
    default_schema: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
    has_ident: bool,
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    if g.include_schema:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SCHEMA,
                schema=sch,
                privileges=(Privilege.USAGE,),
            )
        )
    for cls in tables:
        meta = TableInfo.of(cls)
        c_sch = meta.schema or default_schema
        if c_sch == sch and meta.table:
            out.append(
                GrantSnapshot(
                    role=rname,
                    target_kind=GrantTargetKind.TABLE,
                    schema=sch,
                    table=meta.table,
                    privileges=privs,
                )
            )
    if g.include_sequences and has_ident:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SEQUENCES,
                schema=sch,
                privileges=seq_privs,
            )
        )
    out.extend(_expand_default_priv_grants(rname, g, sch=sch, privs=privs, seq_privs=seq_privs))
    return out


def _expand_role_grant(
    rname: str,
    g: Grant | _RoleGrantProto,
    tables: Sequence[type],
    default_schema: str,
) -> list[GrantSnapshot]:
    if not isinstance(g, Grant):
        return []
    kind = g.kind.lower()
    raw_privs = g.privileges
    privs = _expand_privs(kind, raw_privs)
    sch = g.schema_name or default_schema
    seq_privs = _seq_privs_for_grant(raw_privs)
    has_ident = _schema_has_identity(tables, sch, default_schema)
    if kind == "schema":
        return _expand_schema_grant(
            rname, g, sch=sch, privs=privs, seq_privs=seq_privs, has_ident=has_ident
        )
    if kind == "sequences":
        return [
            GrantSnapshot(
                role=rname, target_kind=GrantTargetKind.SEQUENCES, schema=sch, privileges=privs
            )
        ]
    if kind == "table" and g.table_name:
        return _expand_single_table_grant(rname, g, sch=sch, tname=g.table_name, privs=privs)
    return _expand_tables_grant(
        rname,
        g,
        tables,
        sch=sch,
        default_schema=default_schema,
        privs=privs,
        seq_privs=seq_privs,
        has_ident=has_ident,
    )


def _record_role_def(
    r: object,
    *,
    role_members: dict[str, set[str]],
    seen_role_defs: dict[str, object],
    grants: list[GrantSnapshot],
    tables: Sequence[type],
    default_schema: str,
) -> None:
    rname = _obj_name(r)
    prev_def = seen_role_defs.get(rname)
    if prev_def is not None and prev_def != r:
        raise SchemaLintError(f"Conflicting pg.Role definitions for '{rname}'")
    seen_role_defs[rname] = r
    role_members.setdefault(rname, set())
    if isinstance(r, RoleSnapshot):
        for m in r.members:
            role_members[rname].add(m)
    else:
        assert isinstance(r, Role)
        for rg in r.grants:
            grants.extend(_expand_role_grant(rname, rg, tables, default_schema))


def _collect_table_rbac(
    tables: Sequence[type],
    role_members: dict[str, set[str]],
) -> None:
    for cls in tables:
        meta = TableInfo.of(cls)
        for p in meta.resolved_policies:
            for rn in p.roles:
                if rn != "PUBLIC":
                    role_members.setdefault(rn, set())


def extract_roles_and_grants(
    raw_roles: Sequence[object],
    raw_grants: Sequence[object],
    tables: Sequence[type],
    default_schema: str,
) -> tuple[tuple[RoleSnapshot, ...], tuple[GrantSnapshot, ...]]:
    """Extract normalized role and grant snapshots from declarative model metadata."""
    role_members: dict[str, set[str]] = {}
    seen_role_defs: dict[str, object] = {}
    grants: list[GrantSnapshot] = []
    for r in raw_roles:
        _record_role_def(
            r,
            role_members=role_members,
            seen_role_defs=seen_role_defs,
            grants=grants,
            tables=tables,
            default_schema=default_schema,
        )

    _collect_table_rbac(tables, role_members)

    for g in raw_grants:
        snap = _grant_to_snapshot(g, default_schema)
        if snap is not None:
            if snap.role != "PUBLIC":
                role_members.setdefault(snap.role, set())
            grants.append(snap)

    roles_out = tuple(
        RoleSnapshot(name=n, members=tuple(sorted(m))) for n, m in sorted(role_members.items())
    )
    return roles_out, tuple(grants)
