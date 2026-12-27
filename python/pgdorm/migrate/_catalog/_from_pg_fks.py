"""Live PostgreSQL extension check and cross-boundary foreign-key inspection helpers."""

from collections.abc import Sequence
from dataclasses import dataclass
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
from pgdorm.model import AnyTable, Table, TypeTable
from pgdorm.query import ReadQuery, Select, select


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


@dataclass(frozen=True, kw_only=True, slots=True)
class _Pass2Catalog:
    attr: Sequence[Sequence[object]]
    ad: Sequence[Sequence[object]]
    con: Sequence[Sequence[object]]
    idx: Sequence[Sequence[object]]
    part: Sequence[Sequence[object]]
    pol: Sequence[Sequence[object]]
    desc: Sequence[Sequence[object]]
    rbac_rows: Sequence[Sequence[Sequence[object]]]
    seed_rows: dict[str, Sequence[Sequence[object]]]
    cross_fk_rows: Sequence[Sequence[object]] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class _RelPipeHandles:
    attr: CatalogPipeHandle[Sequence[object]]
    ad: CatalogPipeHandle[Sequence[object]]
    con: CatalogPipeHandle[Sequence[object]]
    idx: CatalogPipeHandle[Sequence[object]]
    part: CatalogPipeHandle[Sequence[object]]
    pol: CatalogPipeHandle[Sequence[object]]
    desc: CatalogPipeHandle[Sequence[object]]


async def extension_installed(pool: CatalogPool, name: str) -> bool:
    """Return True if PostgreSQL extension `name` is installed in the current database."""
    row = await pool.one_or_none(
        select(PgExtension).columns(PgExtension.extname).where(PgExtension.extname == name)
    )
    return row is not None


def build_cross_boundary_fk_select() -> Select[tuple[str, str, str, str, str]]:
    """Build the `pg_constraint` select used to detect cross-boundary foreign keys."""
    src_ns, ref_ns = PgNamespace.alias("src_ns"), PgNamespace.alias("ref_ns")
    src_rel, ref_rel = PgClass.alias("src_rel"), PgClass.alias("ref_rel")
    return (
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


def parse_cross_boundary_fk_rows(
    rows: Sequence[Sequence[object]],
    managed_schemas: Sequence[str],
    *,
    external_tables: Sequence[tuple[str, str]] = (),
) -> tuple[CrossBoundaryFk, ...]:
    """Filter raw `pg_constraint` FK rows to those crossing `managed_schemas`."""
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


async def find_live_cross_boundary_fks(
    pool: CatalogPool,
    managed_schemas: Sequence[str],
    *,
    external_tables: Sequence[tuple[str, str]] = (),
) -> tuple[CrossBoundaryFk, ...]:
    """Find live foreign keys crossing into or out of `managed_schemas`."""
    if not managed_schemas:
        return ()
    rows = await pool.all(build_cross_boundary_fk_select())
    return parse_cross_boundary_fk_rows(rows, managed_schemas, external_tables=external_tables)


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


def _filter_active_rels(
    rel_rows: Sequence[Sequence[object]],
    ignore_tables: frozenset[str],
    *,
    multi: bool,
) -> tuple[list[Sequence[object]], list[tuple[str, str]], set[str]]:
    active_rels: list[Sequence[object]] = []
    target_rels: list[tuple[str, str]] = []
    active_keys: set[str] = set()
    for rel in rel_rows:
        sch, rname, is_part = str(rel[1]), str(rel[2]), bool(rel[7])
        if is_part or rname in ignore_tables or f"{sch}.{rname}" in ignore_tables:
            continue
        active_rels.append(rel)
        target_rels.append((sch, rname))
        active_keys.add(f"{sch}.{rname}" if multi else rname)
    return active_rels, target_rels, active_keys


def _collect_seed_targets(
    type_tables: Sequence[type],
    active_keys: set[str],
    *,
    prim: str,
    multi: bool,
) -> list[tuple[str, AnyTable]]:
    targets: list[tuple[str, AnyTable]] = []
    for tt in type_tables:
        if not issubclass(tt, (Table, TypeTable)):
            continue
        tname = getattr(tt, "__pg_table__", None)
        tsch = getattr(tt, "__pg_schema__", None) or prim
        key = f"{tsch}.{tname}" if multi else str(tname)
        if key in active_keys:
            targets.append((key, tt))
    return targets
