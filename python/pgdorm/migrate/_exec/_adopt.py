"""Brownfield Alembic & Django schema adoption (`adopt_schema`)."""

import asyncio
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from pgdorm.migrate._catalog import (
    MigrationError,
    PgClass,
    PgNamespace,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
    introspect_schemas,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._baseline import baseline_schema
from pgdorm.migrate._exec._ledger_models import LegacyMigrationRecord
from pgdorm.migrate._exec._policy import (
    AdoptOptions,
    AdoptResult,
    MigrationPolicy,
    MigrationTablesArg,
    infer_target_schema,
    resolve_managed_schemas,
)
from pgdorm.migrate._exec._tx_batch import _require_rw_pool
from pgdorm.migrate._exec._verify import _unpack_tables_arg
from pgdorm.migrate._plan import (
    compile_plan,
    diff_snapshots,
    new_migration_version,
    parse_alembic_versions_dir,
    render_python_migration,
    resolve_alembic_lineage,
)
from pgdorm.model import Col, Table, col, pk
from pgdorm.query import insert_many, select
from pgdorm.runtime import Pool


def _write_text_file(out_dir: Path, filename: str, content: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / filename
    out_file.write_text(content, encoding="utf-8")
    return out_file


async def _read_legacy_rows(
    pool: Pool,
    schema: str,
    ver_table: str,
    source: str,
    versions_dir: Path | None,
) -> list[tuple[str, str | None, str, str, datetime | None]]:
    if source == "alembic":
        cls_name = "".join(part.capitalize() for part in ver_table.split("_")) or "AlembicVersion"
        tbl_cls = type(
            cls_name,
            (Table,),
            {"__annotations__": {"version_num": Col[str]}, "version_num": pk()},
            schema=schema,
            read_only=True,
        )
        rows = await pool.all(select(tbl_cls).columns(tbl_cls.version_num))
        heads = [str(r[0] if isinstance(r, tuple) else r) for r in rows]
        if not heads:
            return []
        if versions_dir:
            parsed = parse_alembic_versions_dir(versions_dir)
            lineage = resolve_alembic_lineage(parsed, heads)
            return [
                (
                    rev.revision,
                    ",".join(dict.fromkeys((*rev.down_revision, *rev.depends_on))) or None,
                    rev.title,
                    rev.source_file,
                    rev.create_date,
                )
                for rev in lineage
            ]
        return [(h, None, "", "", None) for h in sorted(heads)]

    cls_name = "".join(part.capitalize() for part in ver_table.split("_")) or "DjangoMigrations"
    tbl_cls = type(
        cls_name,
        (Table,),
        {
            "__annotations__": {
                "id": Col[int],
                "app": Col[str],
                "name": Col[str],
                "applied": Col[datetime | None],
            },
            "id": pk(),
            "app": col(),
            "name": col(),
            "applied": col(),
        },
        schema=schema,
        read_only=True,
    )
    rows = await pool.all(
        select(tbl_cls).columns(tbl_cls.app, tbl_cls.name, tbl_cls.applied).order_by(tbl_cls.id)
    )
    return [(f"{r[0]}.{r[1]}", None, str(r[1]), "", r[2]) for r in rows]


async def adopt_schema(
    pool: Pool,
    tables: MigrationTablesArg,
    *,
    source: str,
    schema: str | None = None,
    options: AdoptOptions | None = None,
) -> AdoptResult:
    """Adopt an existing Alembic or Django schema into `_pgdm` atomically with zero DDL."""
    _require_rw_pool(pool)
    opts = options or AdoptOptions()
    src_norm = source.strip().lower()
    if src_norm not in ("alembic", "django"):
        raise MigrationError(
            f"Unsupported adoption source '{source}'; expected 'alembic' or 'django'"
        )
    tbls, roles, grants, exts = _unpack_tables_arg(tables)
    prim = infer_target_schema(schema or pool.search_path, tbls).split(",", 1)[0].strip()
    ver_table = opts.version_table or (
        "alembic_version" if src_norm == "alembic" else "django_migrations"
    )
    vt_sch = opts.version_table_schema or prim
    exists_row = await pool.one_or_none(
        select(PgClass)
        .columns(PgClass.relname)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(PgNamespace.nspname == vt_sch, PgClass.relname == ver_table)
        .allow_seq_scan(reason="check legacy version table existence")
    )
    if exists_row is None:
        raise MigrationError(f"Legacy {src_norm} table '{vt_sch}.{ver_table}' does not exist")

    legacy_entries = await _read_legacy_rows(pool, vt_sch, ver_table, src_norm, opts.versions_dir)
    if not legacy_entries:
        unit = "revisions" if src_norm == "alembic" else "migrations"
        raise MigrationError(
            f"Legacy {src_norm} table '{vt_sch}.{ver_table}' has no applied {unit}"
        )

    ver = new_migration_version()
    title = opts.title or f"adopt_{src_norm}"
    baseline_rec = await baseline_schema(
        pool,
        tables,
        schema=prim,
        version=ver if opts.as_of is None else None,
        as_of=opts.as_of,
        title=title,
        policy=MigrationPolicy(ignore_tables=opts.ignore_tables | frozenset({ver_table})),
    )

    records = [
        LegacyMigrationRecord(
            migration_record_id=baseline_rec.migration_record_id,
            target_schema=prim,
            source=src_norm,
            legacy_id=leg_id,
            parent_ids=parents,
            title=leg_title,
            source_file=src_file,
            applied_at=applied_at,
        )
        for leg_id, parents, leg_title, src_file, applied_at in legacy_entries
    ]
    inserted = await pool.all(
        insert_many(LegacyMigrationRecord, records).returning(LegacyMigrationRecord)
    )

    rendered_path: str | None = None
    if opts.render_initial and opts.out_dir is not None:
        managed_schemas = resolve_managed_schemas(prim, tbls)
        desired = snapshot_from_tables(
            *tbls,
            schema=prim,
            schemas=managed_schemas,
            roles=roles,
            grants=grants,
            extensions=exts,
        )
        live_probe = await introspect_schemas(pool, managed_schemas, primary_schema=prim)
        canon_des = await canonicalize_snapshot_with_pg(
            pool, desired, installed_extensions=frozenset(live_probe.extensions)
        )
        aligned_target = replace(
            canon_des,
            extensions=tuple(sorted(set(live_probe.extensions) | set(canon_des.extensions))),
        )
        empty = SchemaSnapshot(schema=prim, tables={})
        init_plan = compile_plan(
            diff_snapshots(empty, desired),
            schema=prim,
            version=baseline_rec.version,
            title=title,
            current_snapshot=None,
            target_snapshot=aligned_target,
        )
        out_file = await asyncio.to_thread(
            _write_text_file,
            opts.out_dir,
            f"{init_plan.slug}.py",
            render_python_migration(init_plan),
        )
        rendered_path = str(out_file)

    return AdoptResult(
        source=src_norm,
        baseline_record=baseline_rec,
        legacy_records=tuple(inserted),
        rendered_path=rendered_path,
        recommended_ignore_table=ver_table,
    )
