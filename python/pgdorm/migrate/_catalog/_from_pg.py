"""Pipelined 2-pass live `pg_catalog` schema introspection (`introspect_schemas`)."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from pgdorm.migrate._catalog._canon_helpers import (
    build_pin_pg_catalog_stmt,
    build_restore_search_path_stmt,
)
from pgdorm.migrate._catalog._from_pg_objects import (
    _build_role_and_grant_selects,
    _parse_roles_and_grants_rows,
)
from pgdorm.migrate._catalog._from_pg_parse import LiveTableInputs, as_int, build_live_table
from pgdorm.migrate._catalog._norm_types import sort_type_seeds
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgCollation,
    PgConstraint,
    PgDescription,
    PgExtension,
    PgIndex,
    PgNamespace,
    PgPartitionedTable,
    PgPolicies,
    PgProc,
    PgTrigger,
    PgType,
)
from pgdorm.migrate._catalog._snap_schema import (
    GrantSnapshot,
    RoleSnapshot,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._catalog._types import CrossBoundaryFk
from pgdorm.model import AnyTable, Table, TypeTable, func, lit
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
    trg: Sequence[Sequence[object]] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class _RelPipeHandles:
    attr: CatalogPipeHandle[Sequence[object]]
    ad: CatalogPipeHandle[Sequence[object]]
    con: CatalogPipeHandle[Sequence[object]]
    idx: CatalogPipeHandle[Sequence[object]]
    part: CatalogPipeHandle[Sequence[object]]
    pol: CatalogPipeHandle[Sequence[object]]
    desc: CatalogPipeHandle[Sequence[object]]
    trg: CatalogPipeHandle[Sequence[object]]


def build_cross_boundary_fk_select() -> Select[tuple[str, str, str, str, str]]:
    """Build the `pg_constraint` select used to detect cross-boundary foreign keys."""
    src_ns, ref_ns = PgNamespace.alias("src_ns"), PgNamespace.alias("ref_ns")
    src_cls, ref_cls = PgClass.alias("src_cls"), PgClass.alias("ref_cls")
    return (
        select(PgConstraint)
        .columns(
            src_ns.nspname,
            src_cls.relname,
            PgConstraint.conname,
            ref_ns.nspname,
            ref_cls.relname,
        )
        .join(src_cls, on=PgConstraint.conrelid == src_cls.oid)
        .join(src_ns, on=src_cls.relnamespace == src_ns.oid)
        .join(ref_cls, on=PgConstraint.confrelid == ref_cls.oid)
        .join(ref_ns, on=ref_cls.relnamespace == ref_ns.oid)
        .where(PgConstraint.conparentid == 0)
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
        meta = tt.__pg_meta__
        tname = meta.table
        tsch = meta.schema or prim
        key = f"{tsch}.{tname}" if multi else tname
        if key in active_keys:
            targets.append((key, tt))
    return targets


@runtime_checkable
class _NamedRole(Protocol):
    @property
    def name(self) -> str: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class Pass1Catalog:
    """Result of Pass 1 catalog introspection (`pg_namespace`, `pg_class`, `pg_extension`)."""

    sch_list: tuple[str, ...]
    ns_rows: Sequence[Sequence[object]]
    rel_rows: Sequence[Sequence[object]]
    ext_rows: Sequence[Sequence[object]]
    has_probe_ns: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class _Pass1Handles:
    sch_list: tuple[str, ...]
    probe_ns: str | None
    h_ns: CatalogPipeHandle[Sequence[object]]
    h_rel: CatalogPipeHandle[Sequence[object]]
    h_ext: CatalogPipeHandle[Sequence[object]]

    def resolve(self) -> Pass1Catalog:
        raw_ns = self.h_ns.all()
        if self.probe_ns is None:
            return Pass1Catalog(
                sch_list=self.sch_list,
                ns_rows=raw_ns,
                rel_rows=self.h_rel.all(),
                ext_rows=self.h_ext.all(),
            )
        sch_set = set(self.sch_list)
        has_probe = any(str(r[1]) == self.probe_ns for r in raw_ns)
        filtered_ns = [r for r in raw_ns if str(r[1]) in sch_set]
        return Pass1Catalog(
            sch_list=self.sch_list,
            ns_rows=filtered_ns,
            rel_rows=self.h_rel.all(),
            ext_rows=self.h_ext.all(),
            has_probe_ns=has_probe,
        )


def enqueue_pass1_catalog(
    pipe: CatalogPipeline,
    schemas: Sequence[str],
    *,
    probe_ns: str | None = None,
) -> _Pass1Handles:
    """Enqueue Pass 1 (`pg_namespace`, `pg_class`, `pg_extension`) onto an open pipeline."""
    sch_list = tuple(dict.fromkeys(schemas))
    ns_query_list = (
        [*sch_list, probe_ns]
        if probe_ns is not None and probe_ns not in sch_list
        else list(sch_list)
    )
    h_ns = pipe.add(
        select(PgNamespace)
        .columns(PgNamespace.oid, PgNamespace.nspname)
        .where(PgNamespace.nspname.in_any(ns_query_list))
        .allow_seq_scan(reason="pg_catalog schema introspection")
    )
    h_rel = pipe.add(
        select(PgClass)
        .columns(
            PgClass.oid,
            PgNamespace.nspname,
            PgClass.relname,
            PgClass.relkind,
            PgClass.relpersistence,
            PgClass.relrowsecurity,
            PgClass.relforcerowsecurity,
            PgClass.relispartition,
            PgClass.reloptions,
        )
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(PgNamespace.nspname.in_any(list(sch_list)), PgClass.relkind.in_any(["r", "p"]))
        .allow_seq_scan(reason="pg_catalog relation introspection")
    )
    h_ext = pipe.add(
        select(PgExtension)
        .columns(PgExtension.extname)
        .order_by(PgExtension.extname)
        .allow_seq_scan(reason="pg_catalog extension introspection")
    )
    return _Pass1Handles(sch_list=sch_list, probe_ns=probe_ns, h_ns=h_ns, h_rel=h_rel, h_ext=h_ext)


async def _fetch_pass1(pool: CatalogPool, sch_list: list[str]) -> Pass1Catalog:
    async with pool.pipeline() as pipe:
        handles = enqueue_pass1_catalog(pipe, sch_list)
    return handles.resolve()


def _enqueue_rel_queries(
    pipe: CatalogPipeline, sch_list: list[str], rel_oids: list[int]
) -> _RelPipeHandles:
    idx_rel, tbl_rel = PgClass.alias("idx_rel"), PgClass.alias("tbl_rel")
    coll_ns, type_ns = PgNamespace.alias("coll_ns"), PgNamespace.alias("type_ns")
    h_attr = pipe.add(
        select(PgAttribute)
        .columns(
            PgAttribute.attrelid,
            PgAttribute.attnum,
            PgAttribute.attname,
            func("format_type", PgAttribute.atttypid, PgAttribute.atttypmod),
            PgAttribute.attnotnull,
            PgAttribute.attidentity,
            PgAttribute.attgenerated,
            PgCollation.collname,
            coll_ns.nspname.alias("coll_schema"),
            type_ns.nspname.alias("type_schema"),
        )
        .join(PgClass, on=PgAttribute.attrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .left_join(PgType, on=PgAttribute.atttypid == PgType.oid)
        .left_join(type_ns, on=PgType.typnamespace == type_ns.oid)
        .left_join(PgCollation, on=PgAttribute.attcollation == PgCollation.oid)
        .left_join(coll_ns, on=PgCollation.collnamespace == coll_ns.oid)
        .where(
            PgNamespace.nspname.in_any(sch_list),
            PgClass.relkind.in_any(["r", "p"]),
            PgAttribute.attnum > 0,
            PgAttribute.attisdropped == False,  # noqa: E712
        )
        .order_by(PgAttribute.attrelid, PgAttribute.attnum)
        .allow_seq_scan(reason="pg_catalog attribute introspection")
    )
    h_ad = pipe.add(
        select(PgAttrdef)
        .columns(
            PgAttrdef.adrelid,
            PgAttrdef.adnum,
            func("pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
        )
        .join(PgClass, on=PgAttrdef.adrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(PgNamespace.nspname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog attrdef introspection")
    )
    ref_cls, ref_ns = PgClass.alias("ref_cls"), PgNamespace.alias("ref_ns")
    h_con = pipe.add(
        select(PgConstraint)
        .columns(
            PgConstraint.conrelid,
            PgConstraint.conname,
            PgConstraint.contype,
            PgConstraint.conkey,
            PgConstraint.confrelid,
            PgConstraint.confkey,
            PgConstraint.convalidated,
            PgConstraint.conenforced,
            PgConstraint.condeferrable,
            PgConstraint.condeferred,
            PgConstraint.conperiod,
            func("pg_get_constraintdef", PgConstraint.oid, True),
            ref_ns.nspname.alias("ref_schema"),
            ref_cls.relname.alias("ref_table"),
        )
        .join(PgClass, on=PgConstraint.conrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .left_join(ref_cls, on=PgConstraint.confrelid == ref_cls.oid)
        .left_join(ref_ns, on=ref_cls.relnamespace == ref_ns.oid)
        .where(PgNamespace.nspname.in_any(sch_list), PgConstraint.conparentid == 0)
        .allow_seq_scan(reason="pg_catalog constraint introspection")
    )
    h_idx = pipe.add(
        select(PgIndex)
        .columns(
            PgIndex.indrelid,
            idx_rel.relname,
            PgIndex.indisunique,
            PgIndex.indisprimary,
            PgIndex.indisvalid,
            PgIndex.indnullsnotdistinct,
            idx_rel.reloptions,
            func("pg_get_indexdef", PgIndex.indexrelid),
        )
        .join(tbl_rel, on=PgIndex.indrelid == tbl_rel.oid)
        .join(PgNamespace, on=tbl_rel.relnamespace == PgNamespace.oid)
        .join(idx_rel, on=PgIndex.indexrelid == idx_rel.oid)
        .where(PgNamespace.nspname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog index introspection")
    )
    h_part = pipe.add(
        select(PgPartitionedTable)
        .columns(
            PgPartitionedTable.partrelid,
            PgPartitionedTable.partstrat,
            PgPartitionedTable.partattrs,
            func("pg_get_partkeydef", PgPartitionedTable.partrelid),
        )
        .join(PgClass, on=PgPartitionedTable.partrelid == PgClass.oid)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where(PgNamespace.nspname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog partition introspection")
    )
    h_pol = pipe.add(
        select(PgPolicies)
        .columns(
            PgPolicies.schemaname,
            PgPolicies.tablename,
            PgPolicies.policyname,
            PgPolicies.permissive,
            PgPolicies.roles,
            PgPolicies.cmd,
            PgPolicies.qual,
            PgPolicies.with_check,
        )
        .where(PgPolicies.schemaname.in_any(sch_list))
        .allow_seq_scan(reason="pg_catalog policy introspection")
    )
    h_desc = pipe.add(
        select(PgDescription)
        .columns(PgDescription.objoid, PgDescription.objsubid, PgDescription.description)
        .where(
            PgDescription.classoid == lit("pg_class").cast("regclass", returns=int),
            PgDescription.objoid.in_any(rel_oids),
        )
        .allow_seq_scan(reason="pg_catalog description introspection")
    )
    trg_tbl, trg_ns, proc_ns = (
        PgClass.alias("trg_tbl"),
        PgNamespace.alias("trg_ns"),
        PgNamespace.alias("proc_ns"),
    )
    h_trg = pipe.add(
        select(PgTrigger)
        .columns(
            PgTrigger.tgrelid,
            PgTrigger.tgname,
            PgTrigger.tgenabled,
            PgTrigger.tgtype,
            PgTrigger.tgfoid,
            PgProc.proname,
            proc_ns.nspname.alias("proc_schema"),
            PgProc.prosrc,
        )
        .join(trg_tbl, on=PgTrigger.tgrelid == trg_tbl.oid)
        .join(trg_ns, on=trg_tbl.relnamespace == trg_ns.oid)
        .join(PgProc, on=PgTrigger.tgfoid == PgProc.oid)
        .join(proc_ns, on=PgProc.pronamespace == proc_ns.oid)
        .where(
            trg_ns.nspname.in_any(sch_list),
            PgTrigger.tgisinternal == False,  # noqa: E712
        )
        .allow_seq_scan(reason="pg_catalog trigger introspection")
    )
    return _RelPipeHandles(
        attr=h_attr,
        ad=h_ad,
        con=h_con,
        idx=h_idx,
        part=h_part,
        pol=h_pol,
        desc=h_desc,
        trg=h_trg,
    )


def _enqueue_seed_queries(
    pipe: CatalogPipeline, seed_targets: list[tuple[str, AnyTable]]
) -> list[tuple[str, CatalogPipeHandle[Sequence[object]]]]:
    out: list[tuple[str, CatalogPipeHandle[Sequence[object]]]] = []
    for key, tt in seed_targets:
        if not issubclass(tt, TypeTable):
            continue
        meta = tt.__pg_meta__
        pk_col = meta.columns[meta.pk_order[0]]
        code_col = meta.columns["code"]
        out.append((key, pipe.add(select(tt).columns(pk_col.cast("text", returns=str), code_col))))
    return out


async def _fetch_pass2(
    pool: CatalogPool,
    sch_list: list[str],
    existing_schemas: tuple[str, ...],
    *,
    rel_oids: list[int],
    tracked_roles: frozenset[str],
    seed_targets: list[tuple[str, AnyTable]],
    include_cross_fks: bool = False,
) -> _Pass2Catalog:
    rbac_selects = (
        _build_role_and_grant_selects(existing_schemas, tracked_roles) if tracked_roles else []
    )
    async with pool.pipeline() as pipe:
        if rel_oids:
            pipe.add(build_pin_pg_catalog_stmt())
            rel_h = _enqueue_rel_queries(pipe, sch_list, rel_oids)
            pipe.add(build_restore_search_path_stmt())
        else:
            rel_h = None
        h_rbac = [pipe.add(q) for q in rbac_selects]
        h_seeds = _enqueue_seed_queries(pipe, seed_targets)
        h_cfks = (
            pipe.add(build_cross_boundary_fk_select()) if include_cross_fks and rel_oids else None
        )

    rbac_rows: list[list[Sequence[object]]] = [
        [r for r in h.all() if isinstance(r, Sequence)] for h in h_rbac
    ]
    return _Pass2Catalog(
        attr=rel_h.attr.all() if rel_h is not None else (),
        ad=rel_h.ad.all() if rel_h is not None else (),
        con=rel_h.con.all() if rel_h is not None else (),
        idx=rel_h.idx.all() if rel_h is not None else (),
        part=rel_h.part.all() if rel_h is not None else (),
        pol=rel_h.pol.all() if rel_h is not None else (),
        desc=rel_h.desc.all() if rel_h is not None else (),
        rbac_rows=rbac_rows,
        seed_rows={k: h.all() for k, h in h_seeds},
        cross_fk_rows=h_cfks.all() if h_cfks is not None else (),
        trg=rel_h.trg.all() if rel_h is not None else (),
    )


def _group_by_oid(rows: Sequence[Sequence[object]]) -> dict[int, list[Sequence[object]]]:
    grouped: dict[int, list[Sequence[object]]] = {}
    for row in rows:
        grouped.setdefault(as_int(row[0]), []).append(row)
    return grouped


def _assemble_live_tables(
    active_rels: Sequence[Sequence[object]],
    p2: _Pass2Catalog,
    *,
    multi: bool,
) -> dict[str, TableSnapshot]:
    ad_map = {(as_int(r[0]), as_int(r[1])): str(r[2]) for r in p2.ad if r[2] is not None}
    desc_map = {(as_int(r[0]), as_int(r[1])): str(r[2]) for r in p2.desc if r[2] is not None}
    attrs_by = _group_by_oid(p2.attr)
    cons_by = _group_by_oid(p2.con)
    idxs_by = _group_by_oid(p2.idx)
    trgs_by = _group_by_oid(p2.trg)
    pols_by: dict[tuple[str, str], list[Sequence[object]]] = {}
    for prow in p2.pol:
        pols_by.setdefault((str(prow[0]), str(prow[1])), []).append(prow)
    part_by = {as_int(r[0]): r for r in p2.part}

    tables: dict[str, TableSnapshot] = {}
    for rel in active_rels:
        oid_i = as_int(rel[0])
        sch, rname = str(rel[1]), str(rel[2])
        key = f"{sch}.{rname}" if multi else rname
        tbl = build_live_table(
            LiveTableInputs(
                rel=rel,
                rel_attrs=attrs_by.get(oid_i, ()),
                rel_cons=cons_by.get(oid_i, ()),
                rel_idxs=idxs_by.get(oid_i, ()),
                part_row=part_by.get(oid_i),
                ad_map=ad_map,
                rel_pols=pols_by.get((sch, rname), ()),
                desc_map=desc_map,
                rel_trgs=trgs_by.get(oid_i, ()),
            )
        )
        if key in p2.seed_rows:
            seeds = sort_type_seeds((str(r[0]), str(r[1])) for r in p2.seed_rows[key])
            tbl = replace(tbl, type_seeds=seeds)
        tables[key] = tbl
    return tables


async def finish_introspect_pass2(
    pool: CatalogPool,
    pass1: Pass1Catalog,
    *,
    primary_schema: str,
    ignore_tables: frozenset[str],
    type_tables: Sequence[type],
    tracked_roles: frozenset[str],
    include_cross_fks: bool,
) -> tuple[SchemaSnapshot, tuple[CrossBoundaryFk, ...]]:
    """Run Pass 2 catalog introspection from a pre-fetched `Pass1Catalog` (<= 1 RTT)."""
    sch_list = list(pass1.sch_list)
    existing_schemas = tuple(str(r[1]) for r in pass1.ns_rows)
    exts = tuple(str(r[0]) for r in pass1.ext_rows)
    multi = len(sch_list) > 1

    active_rels, target_rels, active_keys = _filter_active_rels(
        pass1.rel_rows, ignore_tables, multi=multi
    )
    if not active_rels and not tracked_roles:
        return (
            SchemaSnapshot(
                schema=primary_schema, schemas=existing_schemas, tables={}, extensions=exts
            ),
            (),
        )

    seed_targets = _collect_seed_targets(type_tables, active_keys, prim=primary_schema, multi=multi)
    p2 = await _fetch_pass2(
        pool,
        sch_list,
        existing_schemas,
        rel_oids=[as_int(r[0]) for r in active_rels],
        tracked_roles=tracked_roles,
        seed_targets=seed_targets,
        include_cross_fks=include_cross_fks,
    )
    tables = _assemble_live_tables(active_rels, p2, multi=multi)
    out_roles: tuple[RoleSnapshot, ...] = ()
    out_grants: tuple[GrantSnapshot, ...] = ()
    if tracked_roles:
        out_roles, out_grants = _parse_roles_and_grants_rows(
            p2.rbac_rows, target_rels=tuple(target_rels), tracked_roles=tracked_roles
        )
    cfks = parse_cross_boundary_fk_rows(p2.cross_fk_rows, sch_list) if include_cross_fks else ()
    snap = SchemaSnapshot(
        schema=primary_schema,
        schemas=existing_schemas,
        tables=tables,
        extensions=exts,
        roles=out_roles,
        grants=out_grants,
    )
    return snap, cfks


async def _introspect_impl(
    pool: CatalogPool,
    schemas: Sequence[str],
    *,
    primary_schema: str,
    ignore_tables: frozenset[str],
    type_tables: Sequence[type],
    tracked_roles: frozenset[str],
    include_cross_fks: bool,
) -> tuple[SchemaSnapshot, tuple[CrossBoundaryFk, ...]]:
    sch_list = list(dict.fromkeys(schemas))
    if not sch_list:
        return SchemaSnapshot(schema=primary_schema, schemas=(), tables={}), ()
    pass1 = await _fetch_pass1(pool, sch_list)
    return await finish_introspect_pass2(
        pool,
        pass1,
        primary_schema=primary_schema,
        ignore_tables=ignore_tables,
        type_tables=type_tables,
        tracked_roles=tracked_roles,
        include_cross_fks=include_cross_fks,
    )


async def introspect_schemas(
    pool: CatalogPool,
    schemas: Sequence[str],
    *,
    primary_schema: str | None = None,
    default_schema: str | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[type] = (),
    tracked_roles: frozenset[str] = frozenset(),
    roles: Sequence[object] = (),
) -> SchemaSnapshot:
    """Introspect one or more PostgreSQL schemas into a normalized `SchemaSnapshot` (<= 2 RTTs)."""
    prim = primary_schema or default_schema or (schemas[0] if schemas else "public")
    if roles:
        tracked_roles = tracked_roles | frozenset(
            r.name if isinstance(r, _NamedRole) else str(r) for r in roles
        )
    snap, _ = await _introspect_impl(
        pool,
        schemas,
        primary_schema=prim,
        ignore_tables=ignore_tables,
        type_tables=type_tables,
        tracked_roles=tracked_roles,
        include_cross_fks=False,
    )
    return snap


async def introspect_schemas_with_fks(
    pool: CatalogPool,
    schemas: Sequence[str],
    *,
    primary_schema: str | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[type] = (),
    tracked_roles: frozenset[str] = frozenset(),
) -> tuple[SchemaSnapshot, tuple[CrossBoundaryFk, ...]]:
    """Introspect schemas and fuse live cross-boundary FK lookup into Pass 2 (<= 2 RTTs)."""
    prim = primary_schema or (schemas[0] if schemas else "public")
    return await _introspect_impl(
        pool,
        schemas,
        primary_schema=prim,
        ignore_tables=ignore_tables,
        type_tables=type_tables,
        tracked_roles=tracked_roles,
        include_cross_fks=True,
    )
