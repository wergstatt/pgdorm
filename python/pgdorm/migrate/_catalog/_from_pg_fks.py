"""Live PostgreSQL extension check and cross-boundary foreign-key inspection helpers."""

from collections.abc import Sequence
from types import TracebackType
from typing import Protocol, Self

from pgdorm.migrate._catalog._pg_catalog import (
    PgClass,
    PgConstraint,
    PgExtension,
    PgNamespace,
)
from pgdorm.migrate._catalog._snap_schema import SchemaSnapshot
from pgdorm.migrate._catalog._types import CrossBoundaryFk, MigrationError
from pgdorm.query import ReadQuery, select


class CatalogPipeHandle[T](Protocol):
    def all(self) -> Sequence[T]: ...


class CatalogPipeline(Protocol):
    def add[T](self, stmt: ReadQuery[T]) -> CatalogPipeHandle[T]: ...
    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> object: ...


class CatalogPool(Protocol):
    async def all[T](self, stmt: ReadQuery[T]) -> list[T]: ...
    async def one_or_none[T](self, stmt: ReadQuery[T]) -> T | None: ...
    def pipeline(self) -> CatalogPipeline: ...


async def extension_installed(pool: CatalogPool, name: str) -> bool:
    """Return True if PostgreSQL extension `name` is installed in the current database."""
    row = await pool.one_or_none(
        select(PgExtension).columns(PgExtension.extname).where(PgExtension.extname == name)
    )
    return row is not None


async def find_live_cross_boundary_fks(
    pool: CatalogPool,
    managed_schemas: Sequence[str],
    *,
    external_tables: Sequence[tuple[str, str]] = (),
) -> tuple[CrossBoundaryFk, ...]:
    """Find live foreign keys crossing into or out of `managed_schemas`."""
    if not managed_schemas:
        return ()
    src_ns, ref_ns = PgNamespace.alias("src_ns"), PgNamespace.alias("ref_ns")
    src_rel, ref_rel = PgClass.alias("src_rel"), PgClass.alias("ref_rel")
    rows = await pool.all(
        select(PgConstraint)
        .columns(
            src_ns.nspname,
            src_rel.relname,
            PgConstraint.conname,
            ref_ns.nspname,
            ref_rel.relname,
        )
        .join(src_rel, on=PgConstraint.conrelid == src_rel.oid)
        .join(src_ns, on=src_rel.relnamespace == src_ns.oid)
        .join(ref_rel, on=PgConstraint.confrelid == ref_rel.oid)
        .join(ref_ns, on=ref_rel.relnamespace == ref_ns.oid)
        .where(PgConstraint.contype == "f")
        .allow_seq_scan(reason="pg_catalog constraint introspection")
    )
    managed_set, ext_set = set(managed_schemas), set(external_tables)
    out: list[CrossBoundaryFk] = []
    for s_ns, s_tbl, cname, r_ns, r_tbl in rows:
        s_in = str(s_ns) in managed_set
        r_in = str(r_ns) in managed_set
        if s_in == r_in or (str(r_ns), str(r_tbl)) in ext_set:
            continue
        out.append(
            CrossBoundaryFk(
                direction="outward" if s_in else "inward",
                source_schema=str(s_ns),
                source_table=str(s_tbl),
                constraint_name=str(cname),
                target_schema=str(r_ns),
                target_table=str(r_tbl),
            )
        )
    return tuple(out)


async def validate_external_fks(
    pool: CatalogPool,
    desired: SchemaSnapshot,
    *,
    managed_schemas: Sequence[str] | None = None,
) -> None:
    """Verify every foreign key referencing a table outside `managed_schemas` exists live."""
    managed_set = (
        set(managed_schemas)
        if managed_schemas is not None
        else set(desired.schemas or (desired.schema,))
    )
    needed = {
        (fk.ref_schema or desired.schema, fk.ref_table)
        for tbl in desired.tables.values()
        for fk in tbl.foreign_keys
        if (fk.ref_schema or desired.schema) not in managed_set
    }
    if not needed:
        return
    rows = await pool.all(
        select(PgClass)
        .columns(PgNamespace.nspname, PgClass.relname)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(
            PgNamespace.nspname.in_any(sorted({s for s, _ in needed})),
            PgClass.relkind.in_any(["r", "p"]),
        )
        .allow_seq_scan(reason="pg_catalog external FK validation")
    )
    missing = sorted(needed - {(str(s), str(t)) for s, t in rows})
    if missing:
        desc = ", ".join(f"{s}.{t}" for s, t in missing)
        raise MigrationError(f"External FK references missing table {desc}")
