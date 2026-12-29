"""Schema-set validation and topological DDL ordering."""

from collections.abc import Iterable, Mapping, Sequence
from typing import cast

from pgdorm.model._expr import MAX_PG_IDENT_BYTES, PolicySubqueryCheck, SchemaLintError
from pgdorm.model._rules._ir import ResolvedForeignKey
from pgdorm.model._rules._rbac import Grant, Role, validate_role_grants
from pgdorm.model._rules._table_info import table_info


def _tbl_cls_name(tbl: object) -> str:
    return tbl.__name__ if isinstance(tbl, type) else str(tbl)


def _concrete_root[T](tbl: T) -> T:
    root = table_info(tbl).sti_root
    # typing-boundary: STI root table shares the table class hierarchy with variant T
    return cast("T", root) if root is not None else tbl


def _table_key(tbl: object) -> tuple[str | None, str]:
    meta = table_info(tbl)
    return (meta.schema, meta.table)


def _is_permanent_managed(tbl: object) -> bool:
    meta = table_info(tbl)
    return not meta.abstract and not meta.read_only and meta.temp_mode is None


def _dedup_role_grants(
    roles: Mapping[Role, Sequence[Grant]] | Sequence[Role],
) -> tuple[dict[str, Role], dict[str, tuple[Grant, ...]]]:
    items = roles.items() if isinstance(roles, Mapping) else ((r, ()) for r in roles)
    by_name: dict[str, Role] = {}
    grants_by_name: dict[str, tuple[Grant, ...]] = {}
    for role, raw_grants in items:
        if not isinstance(role, Role):
            raise SchemaLintError(f"Registry roles must be pg.Role instances, got {role!r}")
        norm_grants = validate_role_grants(raw_grants)
        prev = by_name.get(role.name)
        if prev is not None:
            if prev != role:
                raise SchemaLintError(
                    f"Conflicting pg.Role definitions for '{role.name}': {prev!r} vs {role!r}"
                )
            if frozenset(grants_by_name[role.name]) != frozenset(norm_grants):
                raise SchemaLintError(
                    f"Conflicting grants for pg.Role '{role.name}': "
                    f"{grants_by_name[role.name]!r} vs {norm_grants!r}"
                )
        by_name[role.name] = role
        grants_by_name[role.name] = norm_grants
    return by_name, grants_by_name


def _validate_roles_and_grants(
    roles: Mapping[Role, Sequence[Grant]] | Sequence[Role],
    managed_keys: set[tuple[str | None, str]],
    managed_schemas: set[str],
) -> dict[str, Role]:
    by_name, grants_by_name = _dedup_role_grants(roles)
    for role_name, role_grants in grants_by_name.items():
        for g in role_grants:
            if g.kind == "table":
                if (g.schema_name, g.table_name) not in managed_keys:
                    raise SchemaLintError(
                        f"Role '{role_name}' grants on {g.schema_name}.{g.table_name}, "
                        "which is not registered in this pg.Registry."
                    )
            elif g.schema_name not in managed_schemas:
                raise SchemaLintError(
                    f"Role '{role_name}' grants on schema '{g.schema_name}', "
                    "which has no managed tables in this pg.Registry."
                )
    return by_name


def _leftmost_indexed_cols(tbl: object) -> set[str]:
    meta = table_info(tbl)
    indexed = {meta.pk_order[0]} if meta.pk_order else set()
    indexed.update(cname for cname, col in meta.columns.items() if col.unique)
    indexed.update(uq.columns[0] for uq in meta.resolved_uniques if uq.columns)
    indexed.update(tc.columns[0] for tc in meta.resolved_temporal if tc.columns)
    indexed.update(
        ix.columns[0]
        for ix in meta.resolved_indexes
        if not ix.exprs and ix.where_sql is None and str(ix.using).lower() == "btree" and ix.columns
    )
    return indexed


def _validate_single_subquery_check(
    tbl: object,
    pol_name: str,
    check: PolicySubqueryCheck,
    all_by_key: dict[tuple[str | None, str], object],
) -> None:
    target = all_by_key.get((check.schema, check.table))
    if target is None:
        qual = f"{check.schema}.{check.table}" if check.schema else check.table
        raise SchemaLintError(
            f"{_tbl_cls_name(tbl)}.{pol_name}: policy subquery references "
            f"unmanaged table '{qual}' (add it to pg.Registry)."
        )
    if not check.is_correlated or check.allow_seq_scan_reason is not None:
        return
    indexed = _leftmost_indexed_cols(target)
    if not any(c in indexed for c in check.filtered_cols):
        raise SchemaLintError(
            f"{_tbl_cls_name(tbl)}.{pol_name}: correlated RLS subquery on "
            f"'{check.table}' filters {check.filtered_cols}, none of which is the leftmost column "
            "of a B-tree index/PK/UNIQUE; add `pg.Index(...)` or `.allow_seq_scan(reason=...)`."
        )


def _validate_policy_subqueries(
    tbl: object,
    role_map: dict[str, Role],
    all_by_key: dict[tuple[str | None, str], object],
) -> None:
    for pol in table_info(tbl).resolved_policies:
        for rname in pol.roles:
            if rname != "PUBLIC" and role_map and rname not in role_map:
                raise SchemaLintError(
                    f"{_tbl_cls_name(tbl)}.{pol.name}: references undeclared role '{rname}'."
                )
        for check in pol.subquery_checks:
            _validate_single_subquery_check(tbl, pol.name, check, all_by_key)


def _unreferenced_id_cols_of(tbl: object) -> list[str]:
    meta = table_info(tbl)
    fk_cols = {c for fk in (*meta.resolved_fks, *meta.logical_fks) for c in fk.columns}
    pk_set = set(meta.pk_order)
    return [
        cname
        for cname, col in meta.columns.items()
        if cname.endswith("_id")
        and cname not in pk_set
        and cname not in fk_cols
        and not col.is_public_id
        and not col.is_logical_fk
    ]


def _validate_unreferenced_id_columns(permanent: list[object]) -> None:
    pk_owners: dict[str, object] = {}
    for tbl in permanent:
        pk_order = table_info(tbl).pk_order
        if len(pk_order) == 1:
            pk_owners[pk_order[0]] = tbl
    unref_seen: dict[str, object] = {}
    for tbl in permanent:
        for cname in _unreferenced_id_cols_of(tbl):
            owner_cls = pk_owners.get(cname)
            if owner_cls is not None and owner_cls is not tbl:
                raise SchemaLintError(
                    f"{_tbl_cls_name(tbl)}.{cname}: unreferenced `*_id` column matches "
                    f"primary key {_tbl_cls_name(owner_cls)}.{cname}; "
                    'declare pgd.fk(...) or pgd.logical_fk(..., reason="...").'
                )
            prev = unref_seen.get(cname)
            if prev is not None and prev is not tbl:
                raise SchemaLintError(
                    f"Unreferenced `*_id` column '{cname}' repeats across permanent tables "
                    f"({_tbl_cls_name(prev)}, {_tbl_cls_name(tbl)}); "
                    'declare pgd.fk(...), pgd.logical_fk(..., reason="..."), '
                    "or extract a shared table."
                )
            unref_seen[cname] = tbl


def _dedup_concrete_roots(tables: Iterable[object]) -> list[object]:
    out: list[object] = []
    seen_ids: set[int] = set()
    for raw_t in tables:
        if table_info(raw_t).abstract:
            continue
        root = _concrete_root(raw_t)
        if id(root) not in seen_ids:
            seen_ids.add(id(root))
            out.append(root)
    return out


def _register_table_indexes(
    ix_by_schema: dict[str | None, dict[str, str]],
    schema: str | None,
    tbl_name: str,
    tbl: object,
) -> None:
    schema_ix = ix_by_schema.setdefault(schema, {})
    for ix in table_info(tbl).resolved_indexes:
        if ix.name in schema_ix:
            raise SchemaLintError(
                f"Duplicate index name '{ix.name}' in schema {schema!r} "
                f"(tables {schema_ix[ix.name]} and {tbl_name})."
            )
        schema_ix[ix.name] = tbl_name


def validate_schema_set(
    tables: Iterable[object],
    *,
    roles: Mapping[Role, Sequence[Grant]] | Sequence[Role] = (),
) -> None:
    """Validate cross-table invariants: physical collisions, index collisions, `*_id`, RBAC/RLS."""
    unique_roots = _dedup_concrete_roots(tables)
    by_key: dict[tuple[str | None, str], object] = {}
    by_trunc_key: dict[tuple[str | None, str], object] = {}
    ix_by_schema: dict[str | None, dict[str, str]] = {}
    permanent: list[object] = []
    managed_keys: set[tuple[str | None, str]] = set()
    managed_schemas: set[str] = set()

    for tbl in unique_roots:
        key = _table_key(tbl)
        prev = by_key.get(key)
        if prev is not None and prev is not tbl:
            raise SchemaLintError(
                f"Duplicate physical table {key[0]}.{key[1]} "
                f"({_tbl_cls_name(prev)} and {_tbl_cls_name(tbl)})."
            )
        by_key[key] = tbl
        trunc_name = key[1].encode("utf-8")[:MAX_PG_IDENT_BYTES].decode("utf-8", errors="ignore")
        trunc_key = (key[0], trunc_name)
        prev_trunc = by_trunc_key.get(trunc_key)
        if prev_trunc is not None and prev_trunc is not tbl:
            raise SchemaLintError(
                f"PostgreSQL 63-byte table name collision in schema {key[0]!r}: "
                f"{_tbl_cls_name(prev_trunc)} and {_tbl_cls_name(tbl)} "
                f"both truncate to {trunc_name!r}."
            )
        by_trunc_key[trunc_key] = tbl
        if _is_permanent_managed(tbl):
            permanent.append(tbl)
            managed_keys.add(key)
            if key[0] is not None:
                managed_schemas.add(key[0])
        _register_table_indexes(ix_by_schema, key[0], key[1], tbl)

    _validate_unreferenced_id_columns(permanent)
    role_map = _validate_roles_and_grants(roles, managed_keys, managed_schemas)
    for tbl in unique_roots:
        _validate_policy_subqueries(tbl, role_map, by_key)


def _build_fk_dep_graph[T](
    deduped: list[T],
) -> tuple[dict[int, set[int]], dict[tuple[int, int], list[ResolvedForeignKey]]]:
    by_key = {_table_key(t): t for t in deduped}
    deps: dict[int, set[int]] = {id(t): set() for t in deduped}
    fk_edges: dict[tuple[int, int], list[ResolvedForeignKey]] = {}
    for t in deduped:
        t_id = id(t)
        for fk in table_info(t).resolved_fks:
            parent = by_key.get((fk.ref_schema, fk.ref_table))
            if parent is None or parent is t:
                continue
            p_id = id(parent)
            deps[t_id].add(p_id)
            fk_edges.setdefault((t_id, p_id), []).append(fk)
    return deps, fk_edges


def _collect_deferred_cycle_fks[T](
    nxt: T,
    deduped: list[T],
    missing: set[int],
    fk_edges: dict[tuple[int, int], list[ResolvedForeignKey]],
) -> list[tuple[T, ResolvedForeignKey]]:
    out: list[tuple[T, ResolvedForeignKey]] = []
    nxt_id = id(nxt)
    for parent in deduped:
        p_id = id(parent)
        if p_id in missing:
            out.extend((nxt, fk) for fk in fk_edges.get((nxt_id, p_id), ()))
    return out


def order_tables_for_ddl[T](
    tables: Sequence[T],
    *,
    default_schema: str | None = None,
) -> tuple[tuple[T, ...], tuple[tuple[T, ResolvedForeignKey], ...]]:
    """Topologically sort tables so FK parents precede children; break cycles via deferred FKs."""
    _ = default_schema
    deduped: list[T] = []
    seen_ids: set[int] = set()
    for t in tables:
        if table_info(t).abstract:
            raise TypeError(f"Cannot generate DDL for abstract mixin {_tbl_cls_name(t)!r}.")
        root = _concrete_root(t)
        if id(root) not in seen_ids:
            seen_ids.add(id(root))
            deduped.append(root)

    deps, fk_edges = _build_fk_dep_graph(deduped)
    remaining = list(deduped)
    placed: list[T] = []
    placed_ids: set[int] = set()
    deferred: list[tuple[T, ResolvedForeignKey]] = []

    while remaining:
        ready = [t for t in remaining if not (deps[id(t)] - placed_ids)]
        if ready:
            nxt = ready[0]
        else:
            nxt = remaining[0]
            deferred.extend(
                _collect_deferred_cycle_fks(nxt, deduped, deps[id(nxt)] - placed_ids, fk_edges)
            )
        remaining.remove(nxt)
        placed.append(nxt)
        placed_ids.add(id(nxt))
    return tuple(placed), tuple(deferred)
