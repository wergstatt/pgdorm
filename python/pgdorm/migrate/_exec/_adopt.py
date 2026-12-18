"""Adopt existing Alembic or Django databases into `_pgdorm` with full provenance."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path

from pgdorm.migrate._catalog import MigrationError, PgClass, PgNamespace
from pgdorm.migrate._exec._batch import unpack_schema_source
from pgdorm.migrate._exec._ledger import read_ledger
from pgdorm.migrate._exec._runner import baseline_schema
from pgdorm.migrate._exec._schema import LegacyMigrationRecord, MigrationRecord
from pgdorm.migrate._exec._verify import require_write_pool, resolve_schema
from pgdorm.migrate._plan import (
    Migration,
    parse_alembic_versions_dir,
    resolve_alembic_lineage,
)
from pgdorm.model import AnyTable, Col, FrozenRegistry, Registry, Table, col, pk
from pgdorm.query import insert_many, select
from pgdorm.runtime import Pool

__all__ = [
    "AdoptOptions",
    "AdoptResult",
    "adopt_schema",
    "adopted_history",
]


class _AlembicVersionBase(Table, abstract=True):
    version_num: Col[str] = pk()


class _DjangoMigrationsBase(Table, abstract=True):
    id: Col[int] = pk()
    app: Col[str] = col()
    name: Col[str] = col()
    applied: Col[datetime] = col()


@cache
def _alembic_version_table(schema: str) -> type[_AlembicVersionBase]:
    class AlembicVersion(_AlembicVersionBase, schema=schema, read_only=True):
        pass

    return AlembicVersion


@cache
def _django_migrations_table(schema: str) -> type[_DjangoMigrationsBase]:
    class DjangoMigrations(_DjangoMigrationsBase, schema=schema, read_only=True):
        pass

    return DjangoMigrations


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParsedLegacyRow:
    legacy_id: str
    app_label: str | None = None
    title: str | None = None
    parent_ids: tuple[str, ...] = ()
    applied_at: datetime | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptOptions:
    """Optional schema, baseline, and ignore overrides for `adopt_schema()`."""

    version_table_schema: str | None = None
    schemas: Sequence[str] | None = None
    title: str | None = None
    as_of: Migration | None = None
    ignore_tables: frozenset[str] = frozenset()


_DEFAULT_ADOPT_OPTIONS = AdoptOptions()


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptResult:
    """Summary returned by `adopt_schema()`."""

    baseline: MigrationRecord
    source_tool: str
    version_table: str
    version_table_schema: str
    imported: tuple[LegacyMigrationRecord, ...]
    heads: tuple[str, ...]


async def _version_table_exists(pool: Pool, *, schema: str, table_name: str) -> bool:
    row = await pool.one_or_none(
        select(PgClass)
        .columns(PgClass.relname)
        .join(PgNamespace)
        .where((PgNamespace.nspname == schema) & (PgClass.relname == table_name))
    )
    return row is not None


async def _load_alembic_rows(
    pool: Pool, *, vt_schema: str, versions_dir: Path | None
) -> tuple[list[_ParsedLegacyRow], tuple[str, ...]]:
    if not await _version_table_exists(pool, schema=vt_schema, table_name="alembic_version"):
        raise MigrationError(f"Alembic version table '{vt_schema}.alembic_version' does not exist.")
    vt = _alembic_version_table(vt_schema)
    live_rows = await pool.all(select(vt).order_by(vt.version_num.asc()))
    heads = tuple(row.version_num for row in live_rows)
    if not heads:
        raise MigrationError(
            f"Alembic version table '{vt_schema}.alembic_version' has no applied revisions."
        )
    if versions_dir is None:
        return [_ParsedLegacyRow(legacy_id=head) for head in heads], heads

    revisions = parse_alembic_versions_dir(versions_dir)
    lineage = resolve_alembic_lineage(revisions, heads)
    parsed = [
        _ParsedLegacyRow(
            legacy_id=rev.revision,
            title=rev.title or None,
            parent_ids=tuple(dict.fromkeys((*rev.down_revision, *rev.depends_on))),
            applied_at=rev.create_date,
        )
        for rev in lineage
    ]
    return parsed, heads


async def _load_django_rows(
    pool: Pool, *, vt_schema: str
) -> tuple[list[_ParsedLegacyRow], tuple[str, ...]]:
    if not await _version_table_exists(pool, schema=vt_schema, table_name="django_migrations"):
        raise MigrationError(
            f"Django migrations table '{vt_schema}.django_migrations' does not exist."
        )
    dt = _django_migrations_table(vt_schema)
    live_rows = await pool.all(select(dt).order_by(dt.id.asc()))
    if not live_rows:
        raise MigrationError(
            f"Django migrations table '{vt_schema}.django_migrations' has no applied migrations."
        )
    latest_by_app: dict[str, str] = {}
    parsed: list[_ParsedLegacyRow] = []
    for row in live_rows:
        legacy_id = f"{row.app}.{row.name}"
        latest_by_app[row.app] = legacy_id
        parsed.append(
            _ParsedLegacyRow(
                legacy_id=legacy_id,
                app_label=row.app,
                title=row.name,
                applied_at=row.applied,
            )
        )
    return parsed, tuple(latest_by_app.values())


async def adopt_schema(
    pool: Pool,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    *,
    source: str,
    versions_dir: Path | None = None,
    schema: str | None = None,
    options: AdoptOptions = _DEFAULT_ADOPT_OPTIONS,
) -> AdoptResult:
    """Baseline an existing Alembic or Django database and import its migration provenance."""
    require_write_pool(pool)
    phys_tables, _, _ = unpack_schema_source(tables)
    target_schema = resolve_schema(pool, schema, tables=phys_tables, schemas=options.schemas)
    vt_schema = options.version_table_schema or target_schema

    if source == "alembic":
        vt_name = "alembic_version"
        parsed_rows, heads = await _load_alembic_rows(
            pool, vt_schema=vt_schema, versions_dir=versions_dir
        )
    elif source == "django":
        vt_name = "django_migrations"
        parsed_rows, heads = await _load_django_rows(pool, vt_schema=vt_schema)
    else:
        raise MigrationError(
            f"Unsupported adoption source {source!r}; expected 'alembic' or 'django'."
        )

    baseline_rec = await baseline_schema(
        pool,
        tables,
        schema=target_schema,
        schemas=options.schemas,
        title=options.title or f"adopt_{source}",
        as_of=options.as_of,
        ignore_tables=options.ignore_tables | {vt_name},
    )
    records = [
        LegacyMigrationRecord(
            adopted_migration_record_id=baseline_rec.migration_record_id,
            target_schema=target_schema,
            source_tool=source,
            legacy_id=item.legacy_id,
            app_label=item.app_label,
            title=item.title,
            parent_ids=list(item.parent_ids),
            applied_at=item.applied_at,
        )
        for item in parsed_rows
    ]
    inserted = await pool.all(
        insert_many(LegacyMigrationRecord, records).returning(LegacyMigrationRecord)
    )
    return AdoptResult(
        baseline=baseline_rec,
        source_tool=source,
        version_table=vt_name,
        version_table_schema=vt_schema,
        imported=tuple(inserted),
        heads=heads,
    )


async def adopted_history(
    pool: Pool, *, target_schema: str | None = None
) -> list[LegacyMigrationRecord]:
    """Return imported `LegacyMigrationRecord` provenance rows for `target_schema`."""
    eff_schema = target_schema or pool._search_path or "public"
    query = (
        select(LegacyMigrationRecord)
        .where(LegacyMigrationRecord.target_schema == eff_schema)
        .order_by(LegacyMigrationRecord.legacy_migration_record_id.asc())
    )
    return await read_ledger(pool, lambda: pool.all(query), [])
