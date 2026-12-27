"""Schema-set validation and topological DDL ordering."""

from collections.abc import Iterable, Sequence

from pgdorm.model._expr import MAX_PG_IDENT_BYTES, PolicySubqueryCheck, SchemaLintError
from pgdorm.model._fields import ColBase
from pgdorm.model._rules._ir import ResolvedForeignKey
from pgdorm.model._rules._rbac import Role


def _concrete_root(tbl: object) -> object:
    root = getattr(tbl, "__pg_sti_root__", None)
    return root if root is not None else tbl


def _table_key(tbl: object) -> tuple[str | None, str]:
    return (getattr(tbl, "__pg_schema__", None), str(getattr(tbl, "__pg_table__", "")))


def _is_permanent_managed(tbl: object) -> bool:
    return (
        not getattr(tbl, "__pg_abstract__", False)
        and not getattr(tbl, "__pg_read_only__", False)
        and getattr(tbl, "__pg_temp_mode__", None) is None
    )


def _dedup_roles(roles: Sequence[Role]) -> dict[str, Role]:
    by_name: dict[str, Role] = {}
    for role in roles:
        if not isinstance(role, Role):
            raise SchemaLintError(f"Registry roles must be pg.Role instances, got {role!r}")
        prev = by_name.get(role.name)
        if prev is not None and prev != role:
            raise SchemaLintError(
                f"Conflicting pg.Role definitions for '{role.name}': {prev!r} vs {role!r}"
            )
        by_name[role.name] = role
    return by_name


def _validate_roles_and_grants(
    roles: Sequence[Role],
    managed_keys: set[tuple[str | None, str]],
    managed_schemas: set[str],
) -> dict[str, Role]:
    by_name = _dedup_roles(roles)
    for role in by_name.values():
        for g in role.grants:
            if g.kind == "table":
                if (g.schema_name, g.table_name) not in managed_keys:
                    raise SchemaLintError(
                        f"Role '{role.name}' grants on {g.schema_name}.{g.table_name}, "
                        "which is not registered in this pg.Registry."
                    )
            elif g.schema_name not in managed_schemas:
                raise SchemaLintError(
                    f"Role '{role.name}' grants on schema '{g.schema_name}', "
                    "which has no managed tables in this pg.Registry."
                )
    return by_name


def _leftmost_indexed_cols(tbl: object) -> set[str]:
    pk_order: tuple[str, ...] = getattr(tbl, "__pg_pk_order__", ())
    cols: dict[str, ColBase] = getattr(tbl, "__pg_columns__", {})
    indexed = {pk_order[0]} if pk_order else set()
    indexed.update(cname for cname, col in cols.items() if col.unique)
    indexed.update(
        uq.columns[0] for uq in getattr(tbl, "__pg_resolved_uniques__", ()) if uq.columns
    )
    indexed.update(
        tc.columns[0] for tc in getattr(tbl, "__pg_resolved_temporal__", ()) if tc.columns
    )
    indexed.update(
        ix.columns[0]
        for ix in getattr(tbl, "__pg_resolved_indexes__", ())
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
            f"{getattr(tbl, '__name__', '')}.{pol_name}: policy subquery references "
            f"unmanaged table '{qual}' (add it to pg.Registry)."
        )
    if not check.is_correlated or check.allow_seq_scan_reason is not None:
        return
    indexed = _leftmost_indexed_cols(target)
    if not any(c in indexed for c in check.filtered_cols):
        raise SchemaLintError(
            f"{getattr(tbl, '__name__', '')}.{pol_name}: correlated RLS subquery on "
            f"'{check.table}' filters {check.filtered_cols}, none of which is the leftmost column "
            "of a B-tree index/PK/UNIQUE; add `pg.Index(...)` or `.allow_seq_scan(reason=...)`."
        )


def _validate_policy_subqueries(
    tbl: object,
    role_map: dict[str, Role],
    all_by_key: dict[tuple[str | None, str], object],
) -> None:
    for pol in getattr(tbl, "__pg_resolved_policies__", ()):
        for rname in pol.roles:
            if rname != "PUBLIC" and role_map and rname not in role_map:
                raise SchemaLintError(
                    f"{getattr(tbl, '__name__', '')}.{pol.name}: "
                    f"references undeclared role '{rname}'."
                )
        for check in pol.subquery_checks:
            _validate_single_subquery_check(tbl, pol.name, check, all_by_key)


def _unreferenced_id_cols_of(tbl: object) -> list[str]:
    cols: dict[str, ColBase] = getattr(tbl, "__pg_columns__", {})
    fk_cols = {
        c
        for fk in (
            *getattr(tbl, "__pg_resolved_fks__", ()),
            *getattr(tbl, "__pg_logical_fks__", ()),
        )
        for c in fk.columns
    }
    pk_set = set(getattr(tbl, "__pg_pk_order__", ()))
    return [
        cname
        for cname, col in cols.items()
        if cname.endswith("_id")
        and cname not in pk_set
        and cname not in fk_cols
        and not col.is_public_id
        and not col.is_logical_fk
    ]


def _validate_unreferenced_id_columns(permanent: list[object]) -> None:
    pk_owners: dict[str, object] = {}
    for tbl in permanent:
        pk_order: tuple[str, ...] = getattr(tbl, "__pg_pk_order__", ())
        if len(pk_order) == 1:
            pk_owners[pk_order[0]] = tbl
    unref_seen: dict[str, object] = {}
    for tbl in permanent:
        for cname in _unreferenced_id_cols_of(tbl):
            owner_cls = pk_owners.get(cname)
            if owner_cls is not None and owner_cls is not tbl:
                raise SchemaLintError(
                    f"{getattr(tbl, '__name__', '')}.{cname}: unreferenced `*_id` column matches "
                    f"primary key {getattr(owner_cls, '__name__', '')}.{cname}; "
                    "declare pg.fk(...) or pg.logical_fk(...)."
                )
            prev = unref_seen.get(cname)
            if prev is not None and prev is not tbl:
                raise SchemaLintError(
                    f"Unreferenced `*_id` column '{cname}' repeats across permanent tables "
                    f"({getattr(prev, '__name__', '')}, {getattr(tbl, '__name__', '')}); "
                    "declare a foreign key or extract a shared table."
                )
            unref_seen[cname] = tbl


def _dedup_concrete_roots(tables: Iterable[object]) -> list[object]:
    out: list[object] = []
    seen_ids: set[int] = set()
    for raw_t in tables:
        if getattr(raw_t, "__pg_abstract__", False):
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
    for ix in getattr(tbl, "__pg_resolved_indexes__", ()):
        if ix.name in schema_ix:
            raise SchemaLintError(
                f"Duplicate index name '{ix.name}' in schema {schema!r} "
                f"(tables {schema_ix[ix.name]} and {tbl_name})."
            )
        schema_ix[ix.name] = tbl_name


def validate_schema_set(tables: Iterable[object], *, roles: Sequence[Role] = ()) -> None:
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
                f"({getattr(prev, '__name__', '')} and {getattr(tbl, '__name__', '')})."
            )
        by_key[key] = tbl
        trunc_name = key[1].encode("utf-8")[:MAX_PG_IDENT_BYTES].decode("utf-8", errors="ignore")
        trunc_key = (key[0], trunc_name)
        prev_trunc = by_trunc_key.get(trunc_key)
        if prev_trunc is not None and prev_trunc is not tbl:
            raise SchemaLintError(
                f"PostgreSQL 63-byte table name collision in schema {key[0]!r}: "
                f"{getattr(prev_trunc, '__name__', '')} and {getattr(tbl, '__name__', '')} "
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


def _build_fk_dep_graph(
    deduped: list[object],
) -> tuple[dict[int, set[int]], dict[tuple[int, int], list[ResolvedForeignKey]]]:
    by_key = {_table_key(t): t for t in deduped}
    deps: dict[int, set[int]] = {id(t): set() for t in deduped}
    fk_edges: dict[tuple[int, int], list[ResolvedForeignKey]] = {}
    for t in deduped:
        t_id = id(t)
        for fk in getattr(t, "__pg_resolved_fks__", ()):
            parent = by_key.get((fk.ref_schema, fk.ref_table))
            if parent is None or parent is t:
                continue
            p_id = id(parent)
            deps[t_id].add(p_id)
            fk_edges.setdefault((t_id, p_id), []).append(fk)
    return deps, fk_edges


def order_tables_for_ddl[T](
    tables: Sequence[T],
    *,
    default_schema: str | None = None,
) -> tuple[tuple[T, ...], tuple[tuple[T, ResolvedForeignKey], ...]]:
    """Topologically sort tables so FK parents precede children; break cycles via deferred FKs."""
    _ = default_schema
    deduped: list[object] = []
    seen_ids: set[int] = set()
    for t in tables:
        if getattr(t, "__pg_abstract__", False):
            raise TypeError(
                f"Cannot generate DDL for abstract mixin {getattr(t, '__name__', t)!r}."
            )
        root = _concrete_root(t)
        if id(root) not in seen_ids:
            seen_ids.add(id(root))
            deduped.append(root)

    deps, fk_edges = _build_fk_dep_graph(deduped)
    remaining = list(deduped)
    placed: list[object] = []
    placed_ids: set[int] = set()
    deferred: list[tuple[object, ResolvedForeignKey]] = []

    while remaining:
        ready = [t for t in remaining if not (deps[id(t)] - placed_ids)]
        if ready:
            nxt = ready[0]
        else:
            nxt = remaining[0]
            for missing_p in sorted(deps[id(nxt)] - placed_ids):
                deferred.extend((nxt, fk) for fk in fk_edges.get((id(nxt), missing_p), ()))
        remaining.remove(nxt)
        placed.append(nxt)
        placed_ids.add(id(nxt))
    return tuple(placed), tuple(deferred)  # ty: ignore[invalid-explicit-return]


__all__ = [
    "order_tables_for_ddl",
    "validate_schema_set",
]
