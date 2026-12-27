"""Schema introspection wrappers, drift checking, role extraction, and dry-run planning."""

from collections.abc import Iterable, Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    DriftReport,
    MigrationError,
    MigrationPlan,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
    find_live_cross_boundary_fks,
    introspect_schemas,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._batch import _group_steps
from pgdorm.migrate._exec._ledger import (
    latest_applied,
    lookup_recorded_snapshot,
    migration_history,
)
from pgdorm.migrate._exec._policy import (
    MigrationPolicy,
    PlannedMigrationUpgrade,
    UpgradeDryRunPlan,
    UpgradeStepGroup,
    infer_target_schema,
    resolve_managed_schemas,
    resolve_target,
)
from pgdorm.migrate._plan import (
    Migration,
    compile_plan,
    detect_drift,
    diff_snapshots,
    verify_migration_chain,
)
from pgdorm.migrate.enums import MigrationStatusEnum
from pgdorm.runtime import Pool, ReadPool

_ROLE_SINGLE_ATTR_KINDS: frozenset[str] = frozenset(
    {
        "grant_schema",
        "revoke_schema",
        "grant_table",
        "revoke_table",
        "grant_schema_sequences",
        "revoke_schema_sequences",
        "alter_default_privileges",
    }
)


def roles_from_ops(ops: Sequence[object]) -> tuple[str, ...]:
    """Extract sorted unique non-PUBLIC role names referenced by a sequence of `MigrationOp`s."""
    found: set[str] = set()
    for op in ops:
        kind = getattr(op, "op_kind", "")
        if kind == "create_role":
            found.add(str(getattr(op, "name", "")))
        elif kind in ("grant_role", "revoke_role"):
            found.add(str(getattr(op, "role", "")))
            found.add(str(getattr(op, "grantee", "")))
        elif kind in _ROLE_SINGLE_ATTR_KINDS:
            found.add(str(getattr(op, "role", "")))
        elif kind == "create_policy":
            for r in getattr(op, "roles", ()):
                found.add(str(r))
    found.discard("PUBLIC")
    found.discard("")
    return tuple(sorted(found))


def _unpack_tables_arg(
    raw: object,
) -> tuple[tuple[type, ...], tuple[object, ...], tuple[object, ...], tuple[object, ...]]:
    if hasattr(raw, "tables") and not isinstance(raw, type):
        return (
            tuple(getattr(raw, "tables", ())),
            tuple(getattr(raw, "roles", ())),
            tuple(getattr(raw, "grants", ())),
            tuple(getattr(raw, "extensions", ())),
        )
    if isinstance(raw, type):
        return ((raw,), (), (), ())
    if isinstance(raw, Iterable):
        return (tuple(t for t in raw if isinstance(t, type)), (), (), ())
    return ((), (), (), ())


async def introspect_schema(
    pool: ReadPool,
    schema: str | None = None,
    *,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[type] = (),
    tracked_roles: frozenset[str] = frozenset(),
    roles: Sequence[object] = (),
) -> SchemaSnapshot:
    """Introspect one or more PostgreSQL schemas into a `SchemaSnapshot`."""
    prim = schema or getattr(pool, "search_path", None) or "public"
    if "," in str(prim):
        prim = str(prim).split(",", 1)[0].strip()
    target_schemas = tuple(schemas) if schemas else (str(prim),)
    return await introspect_schemas(
        pool,
        target_schemas,
        primary_schema=str(prim),
        ignore_tables=ignore_tables,
        type_tables=type_tables,
        tracked_roles=tracked_roles,
        roles=roles,
    )


async def check_drift(
    pool: ReadPool,
    *,
    tables: object = (),
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport:
    """Compare live PostgreSQL schema against target ORM models (or latest baseline)."""
    target = resolve_target(tables, schema=schema, schemas=schemas, ignore_tables=ignore_tables)
    tbls, roles, grants, exts = _unpack_tables_arg(target.tables)
    prim = infer_target_schema(
        target.schema or getattr(pool, "search_path", None), tbls, default="public"
    )
    if "," in prim:
        prim = prim.split(",", 1)[0].strip()
    managed_schemas = resolve_managed_schemas(prim, tbls, schemas=target.schemas)
    desired = snapshot_from_tables(
        *tbls, schema=prim, schemas=managed_schemas, roles=roles, grants=grants, extensions=exts
    )
    applied = await latest_applied(pool, schema=prim)
    if not tbls and not target.schemas and applied is not None and applied.managed_schemas:
        managed_schemas = tuple(applied.managed_schemas)
        desired = snapshot_from_tables(
            *tbls, schema=prim, schemas=managed_schemas, roles=roles, grants=grants, extensions=exts
        )
    tracked = frozenset(r.name for r in desired.roles)
    type_tbls = tuple(t for t in tbls if getattr(t, "__pg_is_type_table__", False))
    live = await introspect_schemas(
        pool,
        managed_schemas,
        primary_schema=prim,
        ignore_tables=target.ignore_tables,
        type_tables=type_tbls,
        tracked_roles=tracked,
    )
    live_hash = live.canonical_hash()
    seed_mismatch = any(
        d_tbl.type_seeds
        and (
            (l_tbl := live.tables.get(k)) is None
            or tuple(sorted(l_tbl.type_seeds)) != tuple(sorted(d_tbl.type_seeds))
        )
        for k, d_tbl in desired.tables.items()
    )
    if (
        applied is not None
        and applied.after_snapshot_hash == live_hash
        and live_hash is not None
        and not live.invalid_indexes
        and not live.unvalidated_constraints
        and not seed_mismatch
    ):
        return DriftReport(
            schema=prim,
            items=(),
            has_baseline=True,
            recorded_hash=applied.after_snapshot_hash,
            live_hash=live_hash,
        )
    recorded_snap = (
        lookup_recorded_snapshot(applied.after_snapshot_hash) if applied is not None else None
    )
    if recorded_snap is not None and not seed_mismatch:
        report = detect_drift(recorded_snap, live)
    else:
        canon_desired = await canonicalize_snapshot_with_pg(pool, desired)
        report = detect_drift(desired, live, canonical_recorded=canon_desired)
    return DriftReport(
        schema=report.schema,
        items=report.items,
        has_baseline=applied is not None,
        invalid_indexes=report.invalid_indexes,
        unvalidated_constraints=report.unvalidated_constraints,
        recorded_hash=(
            applied.after_snapshot_hash
            if applied is not None and applied.after_snapshot_hash is not None
            else report.recorded_hash
        ),
        live_hash=live_hash,
    )


def _record_fk_violation(
    violations: list[str],
    seen: set[tuple[str, str, str, str, str]],
    *,
    tag: str,
    src_schema: str,
    src_table: str,
    fk_name: str,
    ref_schema: str,
    ref_table: str,
) -> None:
    key = (tag, src_schema, src_table, ref_schema, ref_table)
    if key not in seen:
        seen.add(key)
        violations.append(
            f"{tag} FK '{fk_name}' on {src_schema}.{src_table} -> {ref_schema}.{ref_table}"
        )


def _collect_table_fk_violations(
    tbl: object,
    managed_set: set[str],
    primary_schema: str,
    violations: list[str],
    seen: set[tuple[str, str, str, str, str]],
) -> None:
    s_sch = str(getattr(tbl, "schema", None) or primary_schema)
    tname = str(getattr(tbl, "name", ""))
    for fk in getattr(tbl, "foreign_keys", ()):
        r_sch = str(getattr(fk, "ref_schema", None) or primary_schema)
        if r_sch not in managed_set:
            _record_fk_violation(
                violations,
                seen,
                tag="OUTWARD",
                src_schema=s_sch,
                src_table=tname,
                fk_name=str(getattr(fk, "name", "")),
                ref_schema=r_sch,
                ref_table=str(getattr(fk, "ref_table", "")),
            )


def _collect_op_fk_violations(
    ops: Sequence[object],
    managed_set: set[str],
    primary_schema: str,
    violations: list[str],
    seen: set[tuple[str, str, str, str, str]],
) -> None:
    for op in ops:
        kind = getattr(op, "op_kind", "")
        if kind == "create_table":
            _collect_table_fk_violations(
                getattr(op, "table", None), managed_set, primary_schema, violations, seen
            )
        elif kind == "add_foreign_key":
            fk = getattr(op, "fk", None)
            r_sch = str(getattr(fk, "ref_schema", None) or primary_schema)
            if r_sch not in managed_set:
                t_raw = str(getattr(op, "table", ""))
                s_sch, s_tbl = t_raw.split(".", 1) if "." in t_raw else (primary_schema, t_raw)
                _record_fk_violation(
                    violations,
                    seen,
                    tag="OUTWARD",
                    src_schema=s_sch,
                    src_table=s_tbl,
                    fk_name=str(getattr(fk, "name", "")),
                    ref_schema=r_sch,
                    ref_table=str(getattr(fk, "ref_table", "")),
                )


async def enforce_closed_world_fks(
    pool: ReadPool,
    managed_schemas: Sequence[str],
    *,
    desired: SchemaSnapshot | None = None,
    ops: Sequence[object] = (),
    primary_schema: str = "public",
    check_live: bool = True,
) -> None:
    """Reject OUTWARD and INWARD foreign keys crossing the managed schema boundary."""
    managed_set = set(managed_schemas)
    violations: list[str] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    if desired is not None:
        for tbl in desired.tables.values():
            _collect_table_fk_violations(tbl, managed_set, primary_schema, violations, seen)
    _collect_op_fk_violations(ops, managed_set, primary_schema, violations, seen)
    if check_live:
        for cfk in await find_live_cross_boundary_fks(pool, managed_schemas):
            _record_fk_violation(
                violations,
                seen,
                tag=cfk.direction.upper(),
                src_schema=cfk.source_schema,
                src_table=cfk.source_table,
                fk_name=cfk.constraint_name,
                ref_schema=cfk.target_schema,
                ref_table=cfk.target_table,
            )
    if violations:
        raise MigrationError(
            f"Closed-world FK boundary violation across managed schemas {tuple(managed_schemas)}: "
            + "; ".join(violations)
        )


async def plan_migration(
    pool: Pool,
    tables: object = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "plan",
    online: bool | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    policy: MigrationPolicy | None = None,
) -> MigrationPlan:
    """Compute a dry-run `MigrationPlan` from live PostgreSQL state to `tables`."""
    pol = policy or MigrationPolicy()
    eff_online = pol.online if online is None else online
    eff_ignore = pol.ignore_tables | frozenset(ignore_tables)
    tbls, roles, grants, exts = _unpack_tables_arg(tables)
    eff_schemas = tuple(schemas) if schemas is not None else pol.schemas
    prim = infer_target_schema(
        schema or getattr(pool, "search_path", None), tbls, schemas=eff_schemas
    )
    if "," in prim:
        prim = prim.split(",", 1)[0].strip()
    managed = resolve_managed_schemas(prim, tbls, schemas=eff_schemas)
    desired = snapshot_from_tables(
        *tbls, schema=prim, schemas=managed, roles=roles, grants=grants, extensions=exts
    )
    await enforce_closed_world_fks(
        pool, managed, desired=desired, primary_schema=prim, check_live=False
    )
    tracked = frozenset(r.name for r in desired.roles)
    type_tbls = tuple(t for t in tbls if getattr(t, "__pg_is_type_table__", False))
    live = await introspect_schemas(
        pool,
        managed,
        primary_schema=prim,
        ignore_tables=eff_ignore,
        type_tables=type_tbls,
        tracked_roles=tracked,
    )
    if live.tables:
        await enforce_closed_world_fks(
            pool, managed, desired=desired, primary_schema=prim, check_live=True
        )
    canon_desired = await canonicalize_snapshot_with_pg(
        pool, desired, installed_extensions=frozenset(live.extensions)
    )
    ops = diff_snapshots(live, desired, canonical_desired=canon_desired)
    aligned_target = replace(
        canon_desired,
        extensions=tuple(sorted(set(live.extensions) | set(canon_desired.extensions))),
    )
    return compile_plan(
        ops,
        schema=prim,
        title=title,
        online=eff_online,
        current_snapshot=live,
        target_snapshot=aligned_target,
        schemas=managed,
    )


async def plan_upgrade(
    pool: ReadPool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: object = (),
    to: str | None = None,
    policy: MigrationPolicy | None = None,
) -> UpgradeDryRunPlan:
    """Preview pending versioned migrations read-only as an `UpgradeDryRunPlan`."""
    del schemas
    pol = policy or MigrationPolicy()
    verify_migration_chain(migrations)
    tbls, _, _, _ = _unpack_tables_arg(tables)
    prim = infer_target_schema(schema or getattr(pool, "search_path", None), tbls)
    if "," in prim:
        prim = prim.split(",", 1)[0].strip()
    if to is not None and to not in {m.version for m in migrations}:
        raise MigrationError(f"Unknown target migration version {to!r}")
    history = await migration_history(pool, schema=prim)
    applied_vers = {
        rec.version
        for rec in history
        if rec.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
    }
    latest_applied_ver = max(applied_vers) if applied_vers else ""
    pending: list[PlannedMigrationUpgrade] = []
    for mig in migrations:
        if to is not None and mig.version > to:
            break
        if mig.version in applied_vers or (
            latest_applied_ver and mig.version <= latest_applied_ver
        ):
            continue
        plan = compile_plan(
            mig.ops,
            schema=prim,
            version=mig.version,
            title=mig.title,
            online=pol.online,
        )
        pending.append(
            PlannedMigrationUpgrade(
                migration=mig,
                plan=plan,
                groups=tuple(
                    UpgradeStepGroup(steps=tuple(s for _, s in grp), transactional=is_tx)
                    for is_tx, grp in _group_steps(plan.steps)
                ),
            )
        )
    return UpgradeDryRunPlan(schema=prim, migrations=tuple(pending))
