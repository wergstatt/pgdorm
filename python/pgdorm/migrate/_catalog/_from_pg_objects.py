"""Live PostgreSQL role, membership, and ACL grant introspection via typed ORM queries."""

from collections.abc import Awaitable, Sequence
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from pgdorm.migrate._catalog._pg_catalog import (
    PgAuthMembers,
    PgDefaultAcl,
    PgRoles,
)
from pgdorm.migrate._catalog._snap_schema import GrantSnapshot, RoleSnapshot
from pgdorm.migrate.enums import GrantTargetKind, Privilege
from pgdorm.model import Col, Table, col, pk
from pgdorm.query import CompiledQuery, ReadQuery, select
from pgdorm.query import compile as compile_q


class _AclCatalog:
    class PgNamespace(Table, schema="pg_catalog", read_only=True):
        oid: Col[int] = pk()
        nspname: Col[str] = col()
        nspacl: Col[list[str] | None] = col(default=None)

    class PgClass(Table, schema="pg_catalog", read_only=True):
        oid: Col[int] = pk()
        relname: Col[str] = col()
        relnamespace: Col[int] = col()
        relkind: Col[str] = col()
        relacl: Col[list[str] | None] = col(default=None)


_PgNamespaceAcl = _AclCatalog.PgNamespace
_PgClassAcl = _AclCatalog.PgClass

_ACL_CHAR_TO_PRIV: dict[str, Privilege] = {
    "r": Privilege.SELECT,
    "a": Privilege.INSERT,
    "w": Privilege.UPDATE,
    "d": Privilege.DELETE,
    "D": Privilege.TRUNCATE,
    "x": Privilege.REFERENCES,
    "t": Privilege.TRIGGER,
    "U": Privilege.USAGE,
    "C": Privilege.CREATE,
}


class _PipeHandleLike[T](Protocol):
    def all(self) -> list[T]: ...


class _PipelineLike(Protocol):
    def add[T](self, stmt: ReadQuery[T]) -> _PipeHandleLike[T]: ...
    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> object: ...


@runtime_checkable
class _HasPipeline(Protocol):
    def pipeline(self) -> _PipelineLike: ...


@runtime_checkable
class _HasExecutePipeline(Protocol):
    def execute_pipeline(
        self,
        batch: Sequence[CompiledQuery],
        *,
        commit: bool = False,
    ) -> Awaitable[Sequence[tuple[Sequence[Sequence[object]], int]]]: ...


def parse_acl_item(acl: str) -> tuple[str, tuple[Privilege, ...]]:
    """Parse a single PostgreSQL `aclitem` string (`grantee=privs/grantor`)."""
    if "=" not in acl:
        return "PUBLIC", ()
    grantee, rest = acl.split("=", 1)
    priv_chars = rest.split("/", 1)[0]
    role = "PUBLIC" if not grantee else grantee.strip('"')
    privs = list(
        dict.fromkeys(_ACL_CHAR_TO_PRIV[ch] for ch in priv_chars if ch in _ACL_CHAR_TO_PRIV)
    )
    return role, tuple(privs)


def _build_default_acl_select(sch_list: list[str]) -> ReadQuery[object]:
    return (
        select(PgDefaultAcl)
        .columns(
            _PgNamespaceAcl.nspname,
            PgDefaultAcl.defaclobjtype,
            PgDefaultAcl.defaclacl.cast("text[]", returns=list[str]),
        )
        .join(_PgNamespaceAcl, on=PgDefaultAcl.defaclnamespace == _PgNamespaceAcl.oid)
        .where(
            _PgNamespaceAcl.nspname.in_any(sch_list),
            PgDefaultAcl.defaclobjtype.in_any(["r", "S"]),
        )
        .allow_seq_scan(reason="pg_catalog default ACL introspection")
    )


def _build_role_and_grant_selects(
    existing_schemas: Sequence[str],
    tracked_roles: frozenset[str],
    *,
    include_default_acl: bool = True,
) -> list[ReadQuery[object]]:
    role_list = sorted(r for r in tracked_roles if r != "PUBLIC")
    q_roles: ReadQuery[object] = (
        select(PgRoles)
        .columns(PgRoles.rolname)
        .where(PgRoles.rolname.in_any(role_list))
        .order_by(PgRoles.rolname)
        .allow_seq_scan(reason="pg_catalog role introspection")
    )
    selects: list[ReadQuery[object]] = [q_roles]
    if not existing_schemas:
        return selects

    sch_list = list(existing_schemas)
    r_parent = PgRoles.alias("r_parent")
    r_member = PgRoles.alias("r_member")
    q_members: ReadQuery[object] = (
        select(PgAuthMembers)
        .columns(r_parent.rolname.alias("parent_role"), r_member.rolname.alias("member_role"))
        .join(r_parent, on=PgAuthMembers.roleid == r_parent.oid)
        .join(r_member, on=PgAuthMembers.member == r_member.oid)
        .where(r_parent.rolname.in_any(role_list), r_member.rolname.in_any(role_list))
        .allow_seq_scan(reason="pg_catalog role membership introspection")
    )
    q_ns: ReadQuery[object] = (
        select(_PgNamespaceAcl)
        .columns(_PgNamespaceAcl.nspname, _PgNamespaceAcl.nspacl.cast("text[]", returns=list[str]))
        .where(_PgNamespaceAcl.nspname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog namespace ACL introspection")
    )
    q_rel: ReadQuery[object] = (
        select(_PgClassAcl)
        .columns(
            _PgNamespaceAcl.nspname,
            _PgClassAcl.relname,
            _PgClassAcl.relkind,
            _PgClassAcl.relacl.cast("text[]", returns=list[str]),
        )
        .join(_PgNamespaceAcl, on=_PgClassAcl.relnamespace == _PgNamespaceAcl.oid)
        .where(
            _PgNamespaceAcl.nspname.in_any(sch_list),
            _PgClassAcl.relkind.in_any(["r", "p", "S"]),
        )
        .allow_seq_scan(reason="pg_catalog relation ACL introspection")
    )
    selects.extend((q_members, q_ns, q_rel))
    if include_default_acl:
        selects.append(_build_default_acl_select(sch_list))
    return selects


def _compile_role_and_grant_queries(
    existing_schemas: Sequence[str],
    tracked_roles: frozenset[str],
    *,
    include_default_acl: bool = False,
) -> list[CompiledQuery]:
    selects = _build_role_and_grant_selects(
        existing_schemas, tracked_roles, include_default_acl=include_default_acl
    )
    return [compile_q(q) for q in selects]


def _iter_acl_items(acl_arr: object) -> Sequence[object]:
    if isinstance(acl_arr, Sequence) and not isinstance(acl_arr, (str, bytes)):
        return acl_arr
    return ()


def _parse_schema_grants(
    rows: Sequence[Sequence[object]], tracked_with_pub: set[str]
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    for row in rows:
        sch_name, acl_arr = row[0], row[1]
        for item in _iter_acl_items(acl_arr):
            grantee, privs = parse_acl_item(str(item))
            if grantee in tracked_with_pub and privs:
                out.append(
                    GrantSnapshot(
                        role=grantee,
                        target_kind=GrantTargetKind.SCHEMA,
                        schema=str(sch_name),
                        privileges=privs,
                    )
                )
    return out


def _collect_relation_row_grants(
    row: Sequence[object],
    tracked_with_pub: set[str],
    out: list[GrantSnapshot],
    seq_agg: dict[tuple[str, str], set[Privilege]],
) -> None:
    sch_name, rel_name, rel_kind, acl_arr = str(row[0]), str(row[1]), str(row[2]), row[3]
    for item in _iter_acl_items(acl_arr):
        grantee, privs = parse_acl_item(str(item))
        if grantee not in tracked_with_pub or not privs:
            continue
        if rel_kind == "S":
            seq_agg.setdefault((grantee, sch_name), set()).update(privs)
        else:
            out.append(
                GrantSnapshot(
                    role=grantee,
                    target_kind=GrantTargetKind.TABLE,
                    schema=sch_name,
                    table=rel_name,
                    privileges=privs,
                )
            )


def _parse_relation_grants(
    rows: Sequence[Sequence[object]],
    tracked_with_pub: set[str],
    allowed_rels: set[tuple[str, str]] | None = None,
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    seq_agg: dict[tuple[str, str], set[Privilege]] = {}
    for row in rows:
        sch_name, rel_name, rel_kind = str(row[0]), str(row[1]), str(row[2])
        if (
            rel_kind != "S"
            and allowed_rels is not None
            and (sch_name, rel_name) not in allowed_rels
        ):
            continue
        _collect_relation_row_grants(row, tracked_with_pub, out, seq_agg)
    for (grantee, sch_name), privs_set in sorted(seq_agg.items()):
        out.append(
            GrantSnapshot(
                role=grantee,
                target_kind=GrantTargetKind.SEQUENCES,
                schema=sch_name,
                privileges=tuple(sorted(privs_set, key=lambda p: p.value)),
            )
        )
    return out


def _parse_default_acl_grants(
    rows: Sequence[Sequence[object]], tracked_with_pub: set[str]
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    for row in rows:
        sch_name, obj_type, acl_arr = row[0], str(row[1]), row[2]
        kind = (
            GrantTargetKind.DEFAULT_TABLES
            if obj_type == "r"
            else GrantTargetKind.DEFAULT_SEQUENCES
            if obj_type == "S"
            else None
        )
        if kind is None:
            continue
        for item in _iter_acl_items(acl_arr):
            grantee, privs = parse_acl_item(str(item))
            if grantee in tracked_with_pub and privs:
                out.append(
                    GrantSnapshot(
                        role=grantee,
                        target_kind=kind,
                        schema=str(sch_name),
                        privileges=tuple(sorted(privs, key=lambda p: p.value)),
                    )
                )
    return out


def _parse_roles_and_grants_rows(
    rows_list: Sequence[Sequence[Sequence[object]]],
    *,
    target_rels: Sequence[tuple[str, str]],
    tracked_roles: frozenset[str],
) -> tuple[tuple[RoleSnapshot, ...], tuple[GrantSnapshot, ...]]:
    allowed_rels = set(target_rels) if target_rels else None
    existing_role_names = sorted({str(r[0]) for r in (rows_list[0] if rows_list else ())})
    if not existing_role_names:
        return (), ()

    members_map: dict[str, set[str]] = {r: set() for r in existing_role_names}
    if len(rows_list) >= 2:
        for row in rows_list[1]:
            role_name, member_name = str(row[0]), str(row[1])
            if role_name in members_map and member_name in members_map:
                members_map[role_name].add(member_name)

    roles_out = tuple(
        RoleSnapshot(name=rn, members=tuple(sorted(members_map[rn]))) for rn in existing_role_names
    )
    tracked_with_pub = set(existing_role_names) | (
        {"PUBLIC"} if "PUBLIC" in tracked_roles else set()
    )
    grants: list[GrantSnapshot] = []
    if len(rows_list) >= 3:
        grants.extend(_parse_schema_grants(rows_list[2], tracked_with_pub))
    if len(rows_list) >= 4:
        grants.extend(_parse_relation_grants(rows_list[3], tracked_with_pub, allowed_rels))
    if len(rows_list) >= 5:
        grants.extend(_parse_default_acl_grants(rows_list[4], tracked_with_pub))
    return roles_out, tuple(grants)


async def _introspect_roles_and_grants(
    tx: object,
    *,
    existing_schemas: Sequence[str],
    target_rels: Sequence[tuple[str, str]],
    tracked_roles: frozenset[str],
) -> tuple[tuple[RoleSnapshot, ...], tuple[GrantSnapshot, ...]]:
    """Introspect tracked roles, memberships, and schema/table/sequence/default ACLs in 1 RTT."""
    if not tracked_roles:
        return (), ()
    engine = getattr(tx, "_engine", None)
    rust_tx = getattr(tx, "_rust", None)
    has_stub = rust_tx is not None or hasattr(engine, "execute_pipeline")
    if isinstance(tx, _HasPipeline) and not has_stub:
        selects = _build_role_and_grant_selects(existing_schemas, tracked_roles)
        async with tx.pipeline() as pipe:
            handles = [pipe.add(q) for q in selects]
        rows_list: list[Sequence[Sequence[object]]] = [
            [r for r in h.all() if isinstance(r, Sequence)] for h in handles
        ]
    else:
        queries = _compile_role_and_grant_queries(existing_schemas, tracked_roles)
        runner = engine or rust_tx or tx
        if not isinstance(runner, _HasExecutePipeline):
            raise TypeError(f"Unsupported transaction runner: {type(runner).__name__}")
        raw_results = await runner.execute_pipeline(queries, commit=False)
        rows_list = [res[0] for res in raw_results]
    return _parse_roles_and_grants_rows(
        rows_list, target_rels=target_rels, tracked_roles=tracked_roles
    )
