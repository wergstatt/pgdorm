"""Live schema baselining (`baseline_schema`) into `_pgdm` without executing DDL."""

from collections.abc import Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    DriftError,
    DriftReport,
    MigrationError,
    introspect_schemas_with_fks,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._ledger import (
    LeaseOptions,
    acquire_running,
    check_no_active_running,
    complete_migration,
)
from pgdorm.migrate._exec._ledger_models import MigrationRecord
from pgdorm.migrate._exec._ledger_queries import remember_recorded_snapshot
from pgdorm.migrate._exec._policy import (
    MigrationPolicy,
    MigrationTablesArg,
    apply_migration_role_delta,
    infer_target_schema,
    resolve_managed_schemas,
)
from pgdorm.migrate._exec._tx_batch import _require_rw_pool
from pgdorm.migrate._exec._verify import (
    _unpack_tables_arg,
    enforce_closed_world_fks,
)
from pgdorm.migrate._plan import Migration, compile_plan, new_migration_version
from pgdorm.migrate.enums import MigrationModeEnum
from pgdorm.model import TableInfo
from pgdorm.runtime import Pool


def _resolve_baseline_version(
    as_of: Migration | str | None,
    version: str | None,
    prim: str,
    live_hash: str,
    alt_live_hash: str,
) -> str:
    if isinstance(as_of, Migration):
        if as_of.after_snapshot_hash is not None and as_of.after_snapshot_hash not in (
            live_hash,
            alt_live_hash,
        ):
            raise DriftError(
                f"Snapshot hash mismatch: baseline `as_of` migration '{as_of.version}' "
                f"after_snapshot_hash {as_of.after_snapshot_hash[:12]} does not match "
                f"live schema hash {live_hash[:12]}",
                report=DriftReport(
                    schema=prim,
                    items=(),
                    has_baseline=False,
                    recorded_hash=as_of.after_snapshot_hash,
                    live_hash=live_hash,
                ),
            )
        return version or as_of.version
    if isinstance(as_of, str):
        return version or as_of
    return version or new_migration_version()


async def baseline_schema(
    pool: Pool,
    tables: MigrationTablesArg = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    version: str | None = None,
    as_of: Migration | str | None = None,
    title: str = "baseline",
    policy: MigrationPolicy | None = None,
) -> MigrationRecord:
    """Record the current live schema as a `BASELINE` entry in `_pgdm` without DDL."""
    _require_rw_pool(pool)
    pol = policy or MigrationPolicy()
    eff_schemas = tuple(schemas) if schemas is not None else pol.schemas
    tbls, roles, grants, exts = _unpack_tables_arg(tables)
    prim = (
        infer_target_schema(schema or pool.search_path, tbls, schemas=eff_schemas)
        .split(",", 1)[0]
        .strip()
    )
    existing = await check_no_active_running(pool, prim, fetch_latest=True)
    if existing is not None:
        raise MigrationError(
            f"Schema '{prim}' already has applied migration history (latest={existing.version})"
        )
    managed = resolve_managed_schemas(prim, tbls, schemas=eff_schemas)
    desired = snapshot_from_tables(
        *tbls, schema=prim, schemas=managed, roles=roles, grants=grants, extensions=exts
    )
    as_of_roles = (
        apply_migration_role_delta(frozenset(), as_of.ops)[1]
        if isinstance(as_of, Migration)
        else frozenset()
    )
    tracked = frozenset(r.name for r in desired.roles) | as_of_roles
    type_tbls = tuple(t for t in tbls if (m := TableInfo.try_of(t)) is not None and m.is_type_table)
    live, live_cfks = await introspect_schemas_with_fks(
        pool,
        managed,
        primary_schema=prim,
        ignore_tables=pol.ignore_tables,
        type_tables=type_tbls,
        tracked_roles=tracked,
    )
    await enforce_closed_world_fks(
        pool,
        managed,
        desired=desired,
        primary_schema=prim,
        check_live=True,
        prefetched_live_fks=live_cfks,
    )
    live_hash = live.canonical_hash()
    alt_live_hash = replace(live, extensions=desired.extensions).canonical_hash()
    ver = _resolve_baseline_version(as_of, version, prim, live_hash, alt_live_hash)
    plan = compile_plan(
        (), schema=prim, version=ver, title=title, online=pol.online, target_snapshot=live
    )
    remember_recorded_snapshot(live_hash, live)
    rec_id = await acquire_running(
        pool,
        plan,
        mode=MigrationModeEnum.BASELINE,
        lease=LeaseOptions(managed_schemas=managed, managed_roles=tuple(sorted(tracked))),
    )
    return await complete_migration(pool, rec_id, after_snapshot_hash=live_hash)
