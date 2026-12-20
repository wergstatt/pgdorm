"""RBAC role and grant snapshot expansion from declarative `pg.Role` specs."""

from collections import defaultdict
from collections.abc import Sequence

from pgdorm.enums import Privilege
from pgdorm.migrate._catalog._models_objects import GrantSnapshot, RoleSnapshot, TableSnapshot
from pgdorm.migrate.enums import GrantTargetKind
from pgdorm.model import Grant, Role, SchemaLintError

_ALL_TABLE_PRIVS: tuple[Privilege, ...] = (
    Privilege.DELETE,
    Privilege.INSERT,
    Privilege.REFERENCES,
    Privilege.SELECT,
    Privilege.TRIGGER,
    Privilege.TRUNCATE,
    Privilege.UPDATE,
)
_ALL_SEQUENCE_PRIVS: tuple[Privilege, ...] = (Privilege.SELECT, Privilege.UPDATE, Privilege.USAGE)
_DEFAULT_SEQUENCE_PRIVS: tuple[Privilege, ...] = (Privilege.SELECT, Privilege.USAGE)


def _expand_privs(privs: tuple[Privilege, ...], *, target_kind: GrantTargetKind) -> set[Privilege]:
    out: set[Privilege] = set()
    for p in privs:
        if p is Privilege.ALL:
            out.update(_ALL_TABLE_PRIVS if "table" in target_kind else _ALL_SEQUENCE_PRIVS)
        else:
            out.add(p)
    return out


def _expand_tables_grant(
    grant: Grant,
    *,
    role_name: str,
    tables_by_schema: dict[str, list[str]],
    schemas_with_identity: set[str],
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]],
) -> None:
    sch = grant.schema_name
    tprivs = _expand_privs(grant.privileges, target_kind=GrantTargetKind.TABLE)
    for tbl_name in tables_by_schema.get(sch, ()):
        merged[(role_name, GrantTargetKind.TABLE, sch, tbl_name)].update(tprivs)
    if grant.include_schema:
        merged[(role_name, GrantTargetKind.SCHEMA, sch, None)].add(Privilege.USAGE)
    if grant.include_sequences and sch in schemas_with_identity:
        merged[(role_name, GrantTargetKind.SEQUENCES, sch, None)].update(_DEFAULT_SEQUENCE_PRIVS)
    if grant.default_privileges:
        merged[(role_name, GrantTargetKind.DEFAULT_TABLES, sch, None)].update(tprivs)
        if grant.include_sequences:
            merged[(role_name, GrantTargetKind.DEFAULT_SEQUENCES, sch, None)].update(
                _DEFAULT_SEQUENCE_PRIVS
            )


def _expand_grant_into(
    grant: Grant,
    *,
    role_name: str,
    tables_by_schema: dict[str, list[str]],
    schemas_with_identity: set[str],
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]],
) -> None:
    sch = grant.schema_name
    if grant.kind == "schema":
        merged[(role_name, GrantTargetKind.SCHEMA, sch, None)].update(
            _expand_privs(grant.privileges, target_kind=GrantTargetKind.SCHEMA)
        )
        if grant.include_sequences and sch in schemas_with_identity:
            merged[(role_name, GrantTargetKind.SEQUENCES, sch, None)].update(
                _DEFAULT_SEQUENCE_PRIVS
            )
    elif grant.kind == "table":
        merged[(role_name, GrantTargetKind.TABLE, sch, grant.table_name)].update(
            _expand_privs(grant.privileges, target_kind=GrantTargetKind.TABLE)
        )
    elif grant.kind == "tables":
        _expand_tables_grant(
            grant,
            role_name=role_name,
            tables_by_schema=tables_by_schema,
            schemas_with_identity=schemas_with_identity,
            merged=merged,
        )
    elif grant.kind == "sequences":  # pragma: no branch - closed GrantKind union
        merged[(role_name, GrantTargetKind.SEQUENCES, sch, None)].update(
            _expand_privs(grant.privileges, target_kind=GrantTargetKind.SEQUENCES)
        )


def expand_roles_and_grants(
    roles: Sequence[Role],
    table_snaps: dict[str, TableSnapshot],
    *,
    default_schema: str,
) -> tuple[tuple[RoleSnapshot, ...], tuple[GrantSnapshot, ...]]:
    if not roles:
        return (), ()
    tables_by_schema: dict[str, list[str]] = defaultdict(list)
    schemas_with_identity: set[str] = set()
    for tbl in table_snaps.values():
        eff_sch = tbl.schema or default_schema
        tables_by_schema[eff_sch].append(tbl.name)
        if any(c.identity for c in tbl.columns):
            schemas_with_identity.add(eff_sch)
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]] = defaultdict(set)
    role_snaps = tuple(RoleSnapshot(name=r.name) for r in sorted(roles, key=lambda r: r.name))
    for role in roles:
        for grant in role.grants:
            _expand_grant_into(
                grant,
                role_name=role.name,
                tables_by_schema=tables_by_schema,
                schemas_with_identity=schemas_with_identity,
                merged=merged,
            )
    grant_snaps = tuple(
        GrantSnapshot(
            role=r,
            target_kind=kind,
            schema=sch,
            table=tbl_name,
            privileges=tuple(sorted(privs)),
        )
        for (r, kind, sch, tbl_name), privs in sorted(
            merged.items(), key=lambda item: (item[0][0], item[0][1], item[0][2], item[0][3] or "")
        )
        if privs  # pragma: no branch
    )
    return role_snaps, grant_snaps


def merge_roles(base: Sequence[Role], extra: Sequence[Role]) -> tuple[Role, ...]:
    by_name: dict[str, Role] = {}
    out: list[Role] = []
    for role in (*base, *extra):
        prev = by_name.get(role.name)
        if prev is None:
            by_name[role.name] = role
            out.append(role)
        elif prev != role:
            raise SchemaLintError(
                f"Conflicting pg.Role definitions for {role.name!r} in snapshot_from_tables()."
            )
    return tuple(out)
