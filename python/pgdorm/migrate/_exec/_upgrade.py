"""Versioned migration runner (`upgrade_schema`) and chain/schema helpers."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm.migrate._catalog import (
    ChecksumMismatchError,
    CrossBoundaryFk,
    HasSchemaAttr,
    HasTableAttr,
    HistoryDivergenceError,
    MigrationError,
    NamedProto,
    build_cross_boundary_fk_select,
    find_live_cross_boundary_fks,
    introspect_schemas,
    parse_cross_boundary_fk_rows,
)
from pgdorm.migrate._exec._hash_mismatch import build_hash_mismatch_error
from pgdorm.migrate._exec._ledger import (
    MigrationLease,
    _raise_if_active_running,
    accept_migration_schema,
    maybe_cancel_reclaimed,
)
from pgdorm.migrate._exec._ledger_models import MigrationRecord
from pgdorm.migrate._exec._ledger_queries import (
    _is_missing_ledger_error,
    find_already_applied_steps,
    maybe_upgrade_ledger_on_42703,
)
from pgdorm.migrate._exec._policy import (
    MigrationPolicy,
    MigrationTablesArg,
    PlanRunContext,
    StepKey,
    apply_migration_role_delta,
    check_replaces_state,
    infer_target_schema,
    migration_replaces,
    read_only_ignore_tables,
    resolve_managed_schemas,
)
from pgdorm.migrate._exec._runner import _run_compiled_plan
from pgdorm.migrate._exec._tx_batch import _require_rw_pool, _validate_migration_entries
from pgdorm.migrate._exec._verify import _unpack_tables_arg, enforce_closed_world_fks
from pgdorm.migrate._plan import (
    CreateExtension,
    CreateRole,
    CreateSchema,
    CreateTable,
    DropSchema,
    Migration,
    compile_plan,
)
from pgdorm.migrate.enums import MigrationModeEnum, MigrationStatusEnum
from pgdorm.model import TableInfo
from pgdorm.query import select
from pgdorm.runtime import Pool, PostgresError


def _op_schema_hint(op: object) -> str | None:
    if isinstance(op, CreateExtension):
        return None
    if isinstance(op, (CreateSchema, DropSchema)):
        return op.schema or None
    if isinstance(op, CreateTable):
        return op.table.schema or None
    if isinstance(op, HasSchemaAttr) and isinstance(op.schema, str) and op.schema:
        return op.schema
    if isinstance(op, HasTableAttr) and isinstance(op.table, str) and "." in op.table:
        return op.table.split(".", 1)[0]
    return None


def _infer_schemas_from_chain(migs: Sequence[Migration]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(c for m in migs for op in m.ops if (c := _op_schema_hint(op))))


def _check_monotonic_versions(migs: Sequence[Migration]) -> None:
    prev: str | None = None
    for mig in migs:
        if prev is not None and mig.version <= prev:
            raise HistoryDivergenceError(
                f"Migration versions must be strictly increasing: '{mig.version}' <= '{prev}'"
            )
        prev = mig.version


def _analyze_ledger_history(
    history: Sequence[MigrationRecord],
    local_versions: set[str],
    *,
    replaced_versions: frozenset[str] = frozenset(),
    allow_newer: bool,
) -> tuple[dict[str, MigrationRecord], str, str]:
    applied_by_ver: dict[str, MigrationRecord] = {}
    baseline_ver = ""
    max_applied_versioned = ""
    newer_applied: list[str] = []
    for rec in history:
        if rec.migration_status_type_id != int(MigrationStatusEnum.APPLIED):
            continue
        applied_by_ver[rec.version] = rec
        if rec.migration_mode_type_id == int(MigrationModeEnum.BASELINE):
            baseline_ver = rec.version
        elif rec.migration_mode_type_id == int(MigrationModeEnum.VERSIONED):
            max_applied_versioned = max(max_applied_versioned, rec.version)
            if rec.version not in local_versions and rec.version not in replaced_versions:
                newer_applied.append(rec.version)
    if newer_applied and not allow_newer:
        raise HistoryDivergenceError(
            f"Database has newer applied migration(s) not present locally: {newer_applied}"
        )
    return applied_by_ver, baseline_ver, max_applied_versioned


def _check_applied_or_skip(
    mig: Migration,
    *,
    applied_by_ver: dict[str, MigrationRecord],
    baseline_ver: str,
    max_applied_versioned: str,
    local_versions: set[str],
    verify_checksums: bool,
) -> bool:
    if check_replaces_state(mig, applied_vers=applied_by_ver, baseline_ver=baseline_ver) is True:
        return True
    if mig.version in applied_by_ver:
        existing = applied_by_ver[mig.version]
        if (
            verify_checksums
            and existing.migration_mode_type_id == int(MigrationModeEnum.VERSIONED)
            and existing.checksum != mig.checksum
        ):
            raise ChecksumMismatchError(
                f"Checksum mismatch for migration '{mig.version}': "
                f"ledger={existing.checksum}, local={mig.checksum}"
            )
        return True
    if baseline_ver and mig.version <= baseline_ver:
        if baseline_ver not in local_versions:
            raise HistoryDivergenceError(
                f"Migration '{mig.version}' sorts <= baseline version '{baseline_ver}' "
                "and baseline was not pinned to a known migration"
            )
        return True
    if max_applied_versioned and mig.version < max_applied_versioned:
        raise HistoryDivergenceError(
            f"Unapplied migration '{mig.version}' precedes already-applied "
            f"migration '{max_applied_versioned}'"
        )
    return False


def _check_required_extensions(installed: Sequence[str], required: frozenset[str]) -> None:
    missing = sorted(required - set(installed))
    if missing:
        if len(missing) == 1:
            raise MigrationError(f"Extension '{missing[0]}' is not installed")
        joined = ", ".join(f"'{ext}'" for ext in missing)
        raise MigrationError(f"Extensions {joined} are not installed")


async def _verify_before_hash(
    pool: Pool,
    mig: Migration,
    chain: _UpgradeChainCtx,
    *,
    managed_schs: tuple[str, ...],
    tracked_roles: frozenset[str],
    required_extensions: frozenset[str] = frozenset(),
    prior_migrations: Sequence[Migration] = (),
) -> None:
    if mig.before_snapshot_hash is None:
        return
    live_before = await introspect_schemas(
        pool,
        managed_schs,
        primary_schema=chain.prim,
        ignore_tables=chain.pol.ignore_tables,
        type_tables=chain.type_tbls,
        tracked_roles=tracked_roles,
    )
    _check_required_extensions(live_before.extensions, required_extensions)
    if chain.accept_schema == mig.version:
        return
    bh = live_before.canonical_hash()
    if mig.before_snapshot_hash != bh:
        raise await build_hash_mismatch_error(
            pool,
            phase="before",
            schema=chain.prim,
            version=mig.version,
            expected_hash=mig.before_snapshot_hash,
            live_snap=live_before,
            expected_migrations=prior_migrations,
            applied=False,
        )


def _initial_active_roles(
    migs: Sequence[Migration],
    history: Sequence[MigrationRecord],
    t_roles: Iterable[object],
) -> frozenset[str]:
    local_vers = {m.version for m in migs}
    replaced_vers = {rv for m in migs for rv in migration_replaces(m)}
    pre_chain = [
        r
        for r in history
        if r.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
        and r.version not in local_vers
        and r.version not in replaced_vers
        and r.managed_roles is not None
    ]
    if pre_chain:
        return frozenset(pre_chain[-1].managed_roles or ())
    created_in_chain = {op.name for m in migs for op in m.ops if isinstance(op, CreateRole)}
    t_names = {r.name if isinstance(r, NamedProto) else str(r) for r in t_roles}
    return frozenset(t_names - created_in_chain)


@dataclass(frozen=True, kw_only=True, slots=True)
class _UpgradeChainCtx:
    prim: str
    tbls: tuple[type, ...]
    explicit_schemas: tuple[str, ...]
    chain_managed: tuple[str, ...]
    initial_roles: frozenset[str]
    type_tbls: tuple[type, ...]
    exp_exts: tuple[str, ...]
    pol: MigrationPolicy
    failed_keys: frozenset[str] = frozenset()
    accept_schema: str | None = None


async def _fetch_history_and_live_fks(
    pool: Pool,
    prim: str,
    managed_schemas: tuple[str, ...],
    *,
    reclaim_leases: bool = False,
) -> tuple[list[MigrationRecord], tuple[CrossBoundaryFk, ...]]:
    hist_q = (
        select(MigrationRecord)
        .where(MigrationRecord.target_schema == prim)
        .order_by(MigrationRecord.migration_record_id)
    )
    retried = False
    while True:
        try:
            async with pool.pipeline() as pipe:
                h_reclaim = pipe.add(MigrationLease.reclaim_stmt(prim)) if reclaim_leases else None
                h_hist = pipe.add(hist_q)
                h_fks = pipe.add(build_cross_boundary_fk_select())
            reclaimed_rows = h_reclaim.all() if h_reclaim is not None else ()
            history = list(h_hist.all())
            live_fks = parse_cross_boundary_fk_rows(h_fks.all(), managed_schemas)
            break
        except PostgresError as exc:
            if not retried and await maybe_upgrade_ledger_on_42703(pool, exc):
                retried = True
                continue
            if not _is_missing_ledger_error(exc):
                raise
            return [], await find_live_cross_boundary_fks(pool, managed_schemas)
    if reclaim_leases:
        await maybe_cancel_reclaimed(pool, reclaimed_rows)
        running_id = int(MigrationStatusEnum.RUNNING)
        active = next((r for r in history if r.migration_status_type_id == running_id), None)
        _raise_if_active_running(active, prim)
    return history, live_fks


def _failed_retry_keys(history: Sequence[MigrationRecord]) -> frozenset[str]:
    applied_ids = [
        r.migration_record_id
        for r in history
        if r.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
    ]
    min_id = max(applied_ids) if applied_ids else 0
    return frozenset(
        r.version
        for r in history
        if r.migration_status_type_id == int(MigrationStatusEnum.FAILED)
        and r.migration_record_id > min_id
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _SingleMigRunOpts:
    parent_version: str | None = None
    before_roles: frozenset[str] = frozenset()
    after_roles: frozenset[str] = frozenset()
    required_extensions: frozenset[str] = frozenset()
    prior_migrations: tuple[Migration, ...] = ()
    through_migrations: tuple[Migration, ...] = ()


async def _apply_single_migration(
    pool: Pool,
    mig: Migration,
    chain: _UpgradeChainCtx,
    opts: _SingleMigRunOpts,
) -> MigrationRecord:
    plan = compile_plan(
        mig.ops, schema=chain.prim, version=mig.version, title=mig.title, online=chain.pol.online
    )
    managed_schs = (
        resolve_managed_schemas(chain.prim, chain.tbls, schemas=chain.explicit_schemas, ops=mig.ops)
        if chain.explicit_schemas
        else chain.chain_managed
    )
    await enforce_closed_world_fks(
        pool, managed_schs, ops=mig.ops, primary_schema=chain.prim, check_live=False
    )
    already: Mapping[StepKey, int] = (
        await find_already_applied_steps(pool, target_schema=chain.prim, version=mig.version)
        if mig.version in chain.failed_keys
        else {}
    )
    if not already:
        await _verify_before_hash(
            pool,
            mig,
            chain,
            managed_schs=managed_schs,
            tracked_roles=opts.before_roles,
            required_extensions=opts.required_extensions,
            prior_migrations=opts.prior_migrations,
        )
    return await _run_compiled_plan(
        pool,
        plan,
        mode=MigrationModeEnum.VERSIONED,
        policy=chain.pol,
        ctx=PlanRunContext(
            parent_version=opts.parent_version,
            after_hash_schemas=managed_schs,
            expected_after_hash=mig.after_snapshot_hash,
            tracked_roles=opts.after_roles,
            managed_roles=tuple(sorted(opts.after_roles)),
            already_applied_steps=already,
            managed_schemas=managed_schs,
            expected_migrations=opts.through_migrations,
            accept_schema=chain.accept_schema == mig.version,
        ),
    )


def _resolve_applied_record(
    mig: Migration, applied_by_ver: Mapping[str, MigrationRecord]
) -> MigrationRecord | None:
    rec = applied_by_ver.get(mig.version)
    if rec is not None:
        return rec
    reps = migration_replaces(mig)
    return next((applied_by_ver[v] for v in reversed(reps) if v in applied_by_ver), None)


async def _maybe_accept_existing(
    pool: Pool,
    mig: Migration,
    chain: _UpgradeChainCtx,
    rec_existing: MigrationRecord | None,
    applied_records: list[MigrationRecord],
) -> None:
    if (
        chain.accept_schema == mig.version
        and rec_existing is not None
        and rec_existing.snapshot_verified is False
    ):
        accepted = await accept_migration_schema(
            pool,
            rec_existing.migration_record_id,
            detail=f"Accepted live schema state for migration '{mig.version}'",
        )
        applied_records.append(accepted)


async def _apply_pending_chain(
    pool: Pool,
    migs: Sequence[Migration],
    chain: _UpgradeChainCtx,
    *,
    history: Sequence[MigrationRecord],
    live_fks: Sequence[CrossBoundaryFk],
    eff_target: str | None,
) -> list[MigrationRecord]:
    local_versions = {m.version for m in migs}
    replaced_versions = frozenset(rv for m in migs for rv in migration_replaces(m))
    applied_by_ver, baseline_ver, max_ver = _analyze_ledger_history(
        history,
        local_versions,
        replaced_versions=replaced_versions,
        allow_newer=chain.pol.allow_newer_migrations,
    )
    applied_vers = [
        r.version for r in history if r.migration_status_type_id == int(MigrationStatusEnum.APPLIED)
    ]
    prev_parent: str | None = applied_vers[-1] if applied_vers else None
    active_roles = chain.initial_roles
    applied_records: list[MigrationRecord] = []
    checked_live_fks = False
    prior_exts: set[str] = set()
    for idx, mig in enumerate(migs):
        if eff_target is not None and mig.version > eff_target:
            break
        mig_exts = {op.name for op in mig.ops if isinstance(op, CreateExtension)}
        before_roles, after_roles = apply_migration_role_delta(active_roles, mig.ops)
        if _check_applied_or_skip(
            mig,
            applied_by_ver=applied_by_ver,
            baseline_ver=baseline_ver,
            max_applied_versioned=max_ver,
            local_versions=local_versions,
            verify_checksums=chain.pol.verify_checksums,
        ):
            rec_existing = _resolve_applied_record(mig, applied_by_ver)
            await _maybe_accept_existing(pool, mig, chain, rec_existing, applied_records)
            active_roles = (
                frozenset(rec_existing.managed_roles)
                if rec_existing is not None and rec_existing.managed_roles is not None
                else after_roles
            )
            prior_exts.update(mig_exts)
            continue
        if not checked_live_fks:
            await enforce_closed_world_fks(
                pool, chain.chain_managed, check_live=True, prefetched_live_fks=live_fks
            )
            checked_live_fks = True
        later_exts = {
            op.name for later in migs[idx:] for op in later.ops if isinstance(op, CreateExtension)
        }
        req_exts = frozenset(prior_exts) | (frozenset(chain.exp_exts) - later_exts)
        rec = await _apply_single_migration(
            pool,
            mig,
            chain,
            _SingleMigRunOpts(
                parent_version=prev_parent,
                before_roles=before_roles,
                after_roles=after_roles,
                required_extensions=req_exts,
                prior_migrations=tuple(migs[:idx]),
                through_migrations=tuple(migs[: idx + 1]),
            ),
        )
        applied_records.append(rec)
        prev_parent = rec.version
        active_roles = after_roles
        prior_exts.update(mig_exts)
    return applied_records


async def upgrade_schema(
    pool: Pool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: MigrationTablesArg = None,
    to: str | None = None,
    target_version: str | None = None,
    policy: MigrationPolicy | None = None,
) -> list[MigrationRecord]:
    """Apply pending versioned `Migration` definitions in chronological order."""
    migs = _validate_migration_entries(migrations, caller="upgrade_schema()")
    _require_rw_pool(pool)
    _check_monotonic_versions(migs)
    pol = policy or MigrationPolicy()
    tbls, t_roles, _, t_exts = (
        _unpack_tables_arg(tables) if tables is not None else ((), (), (), ())
    )
    explicit_schemas = tuple(schemas) if schemas is not None else pol.schemas
    inferred_schemas = explicit_schemas or _infer_schemas_from_chain(migs)
    raw_prim = infer_target_schema(schema or pool.search_path, tbls, schemas=inferred_schemas)
    prim = raw_prim.split(",", 1)[0].strip()
    ro_ignore = read_only_ignore_tables(tbls, primary_schema=prim)
    if ro_ignore:
        pol = replace(pol, ignore_tables=pol.ignore_tables | ro_ignore)
    all_chain_ops = tuple(op for m in migs for op in m.ops)
    chain_managed = resolve_managed_schemas(prim, tbls, schemas=inferred_schemas, ops=all_chain_ops)
    history, live_fks = await _fetch_history_and_live_fks(
        pool, prim, chain_managed, reclaim_leases=bool(migs)
    )
    if not migs:
        _analyze_ledger_history(history, set(), allow_newer=pol.allow_newer_migrations)
        await enforce_closed_world_fks(
            pool, chain_managed, check_live=True, prefetched_live_fks=live_fks
        )
        return []

    eff_target = to if to is not None else target_version
    mig_vers = {m.version for m in migs}
    if eff_target is not None and eff_target not in mig_vers:
        raise MigrationError(f"Unknown target migration version {eff_target!r}")
    eff_accept = pol.accept_schema
    if eff_accept is not None and eff_accept not in mig_vers:
        raise MigrationError(f"Unknown migration version for accept_schema: {eff_accept!r}")
    type_tbls = tuple(t for t in tbls if (m := TableInfo.try_of(t)) is not None and m.is_type_table)
    exp_exts = tuple(sorted({e.name if isinstance(e, NamedProto) else str(e) for e in t_exts}))
    chain = _UpgradeChainCtx(
        prim=prim,
        tbls=tbls,
        explicit_schemas=explicit_schemas,
        chain_managed=chain_managed,
        initial_roles=_initial_active_roles(migs, history, t_roles),
        type_tbls=type_tbls,
        exp_exts=exp_exts,
        pol=pol,
        failed_keys=_failed_retry_keys(history),
        accept_schema=eff_accept,
    )
    return await _apply_pending_chain(
        pool, migs, chain, history=history, live_fks=live_fks, eff_target=eff_target
    )
