"""RBAC role and declarative grant extraction from Python model definitions."""

from collections.abc import Sequence

from pgdorm.migrate._catalog._snap_schema import GrantSnapshot, RoleSnapshot
from pgdorm.migrate.enums import GrantTargetKind, Privilege
from pgdorm.model import SchemaLintError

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


def _obj_name(val: object) -> str:
    name = getattr(val, "name", None)
    return str(name) if name is not None else str(val)


def _iter_attr_seq(obj: object, attr: str) -> Sequence[object]:
    raw = getattr(obj, attr, ())
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return raw
    return ()


def _grant_to_snapshot(g: object, default_schema: str) -> GrantSnapshot | None:
    rname = _obj_name(getattr(g, "role", ""))
    privs = tuple(
        p if isinstance(p, Privilege) else Privilege(str(p).upper())
        for p in _iter_attr_seq(g, "privileges")
    )
    kind_raw = getattr(g, "target_kind", None)
    if kind_raw is not None:
        kind = (
            kind_raw
            if isinstance(kind_raw, GrantTargetKind)
            else GrantTargetKind(str(kind_raw).lower())
        )
        sch_attr = getattr(g, "schema", None)
        tbl_attr = getattr(g, "table", None)
        return GrantSnapshot(
            role=rname,
            target_kind=kind,
            schema=str(sch_attr) if sch_attr else default_schema,
            table=str(tbl_attr) if tbl_attr is not None else None,
            privileges=privs,
        )
    on_obj = getattr(g, "on", None)
    if isinstance(on_obj, type) and hasattr(on_obj, "__pg_table__"):
        sch = str(getattr(on_obj, "__pg_schema__", None) or default_schema)
        return GrantSnapshot(
            role=rname,
            target_kind=GrantTargetKind.TABLE,
            schema=sch,
            table=str(getattr(on_obj, "__pg_table__", "")),
            privileges=privs,
        )
    if isinstance(on_obj, str):
        return GrantSnapshot(
            role=rname, target_kind=GrantTargetKind.SCHEMA, schema=on_obj, privileges=privs
        )
    return None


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
        c_sch = str(getattr(cls, "__pg_schema__", None) or default_schema)
        if c_sch != sch:
            continue
        col_defs = getattr(cls, "__pg_columns__", {})
        if isinstance(col_defs, dict) and any(
            getattr(col, "identity", False) for col in col_defs.values()
        ):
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
    g: object,
    *,
    sch: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
    has_ident: bool,
) -> list[GrantSnapshot]:
    out = [
        GrantSnapshot(role=rname, target_kind=GrantTargetKind.SCHEMA, schema=sch, privileges=privs)
    ]
    if getattr(g, "include_sequences", False) and has_ident:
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
    g: object,
    *,
    sch: str,
    tname: str,
    privs: tuple[Privilege, ...],
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    if getattr(g, "include_schema", False):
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
    g: object,
    *,
    sch: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
) -> list[GrantSnapshot]:
    if not getattr(g, "default_privileges", False):
        return []
    out = [
        GrantSnapshot(
            role=rname,
            target_kind=GrantTargetKind.DEFAULT_TABLES,
            schema=sch,
            privileges=privs,
        )
    ]
    if getattr(g, "include_sequences", False):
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
    g: object,
    tables: Sequence[type],
    *,
    sch: str,
    default_schema: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
    has_ident: bool,
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    if getattr(g, "include_schema", False):
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SCHEMA,
                schema=sch,
                privileges=(Privilege.USAGE,),
            )
        )
    for cls in tables:
        c_sch = str(getattr(cls, "__pg_schema__", None) or default_schema)
        c_tbl = getattr(cls, "__pg_table__", None)
        if c_sch == sch and c_tbl:
            out.append(
                GrantSnapshot(
                    role=rname,
                    target_kind=GrantTargetKind.TABLE,
                    schema=sch,
                    table=str(c_tbl),
                    privileges=privs,
                )
            )
    if getattr(g, "include_sequences", False) and has_ident:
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
    g: object,
    tables: Sequence[type],
    default_schema: str,
) -> list[GrantSnapshot]:
    kind = str(getattr(g, "kind", "")).lower()
    raw_privs = _iter_attr_seq(g, "privileges")
    privs = _expand_privs(kind, raw_privs)
    sch = str(getattr(g, "schema_name", None) or getattr(g, "schema", None) or default_schema)
    tname_raw = getattr(g, "table_name", None) or getattr(g, "table", None)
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
    if kind == "table" and tname_raw:
        return _expand_single_table_grant(rname, g, sch=sch, tname=str(tname_raw), privs=privs)
    if kind == "tables":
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
    return []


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
    for m in _iter_attr_seq(r, "members"):
        role_members[rname].add(_obj_name(m))
    for p in _iter_attr_seq(r, "in_roles"):
        role_members.setdefault(_obj_name(p), set()).add(rname)
    for rg in _iter_attr_seq(r, "grants"):
        grants.extend(_expand_role_grant(rname, rg, tables, default_schema))


def _collect_table_rbac(
    tables: Sequence[type],
    all_grants: list[object],
    role_members: dict[str, set[str]],
) -> None:
    for cls in tables:
        all_grants.extend(_iter_attr_seq(cls, "__pg_grants__"))
        for p in _iter_attr_seq(cls, "__pg_resolved_policies__"):
            for rn in _iter_attr_seq(p, "roles"):
                rn_str = str(rn)
                if rn_str != "PUBLIC":
                    role_members.setdefault(rn_str, set())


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

    all_grants: list[object] = list(raw_grants)
    _collect_table_rbac(tables, all_grants, role_members)

    for g in all_grants:
        rname = _obj_name(getattr(g, "role", ""))
        if rname != "PUBLIC":
            role_members.setdefault(rname, set())
        snap = _grant_to_snapshot(g, default_schema)
        if snap is not None:
            grants.append(snap)

    roles_out = tuple(
        RoleSnapshot(name=n, members=tuple(sorted(m))) for n, m in sorted(role_members.items())
    )
    return roles_out, tuple(grants)
