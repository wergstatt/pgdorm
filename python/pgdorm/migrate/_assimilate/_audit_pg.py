"""Live PostgreSQL onboarding audit & `pg_depend` extension auto-discovery."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from pgdorm.migrate._assimilate._audit import analyze_onboarding
from pgdorm.migrate._assimilate._audit_models import (
    CatalogExtras,
    ExclusionConstraintInfo,
    FkMetaInfo,
    OnboardingReport,
    RoutineInfo,
    TriggerInfo,
    ViewInfo,
)
from pgdorm.migrate._catalog import (
    FunctionSnapshot,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgDepend,
    PgEnum,
    PgExtension,
    PgInherits,
    PgNamespace,
    PgPolicy,
    PgProc,
    PgRewrite,
    PgTrigger,
    PgType,
    SchemaSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
    as_int,
    build_ext_owner_map,
    catalog_pipeline,
    classify_pg_types,
    filter_extension_rels,
    find_live_cross_boundary_fks,
    introspect_schema,
    introspect_schemas,
)
from pgdorm.migrate._plan import sync_object_mirror
from pgdorm.migrate.enums import RoutineKind
from pgdorm.query import ResultRow, func, lit, select
from pgdorm.runtime import Pipeline, Pool, Transaction

_CONFUPD_MAP: frozendict[str, str] = frozendict(
    {"r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class RelInventory:
    table_oids: list[int]
    view_oids: list[int]
    table_name_by_oid: dict[int, str]
    view_seed: tuple[tuple[int, str, bool], ...]
    foreign_tables: tuple[str, ...]
    non_part_table_oids: list[int]
    table_row_estimates: dict[str, int]


def classify_relations(rel_rows: Sequence[ResultRow]) -> RelInventory:
    table_oids: list[int] = []
    view_oids: list[int] = []
    table_name_by_oid: dict[int, str] = {}
    view_seed: list[tuple[int, str, bool]] = []
    foreign_tables: list[str] = []
    non_part_oids: list[int] = []
    row_estimates: dict[str, int] = {}
    for row in rel_rows:
        oid_raw, name_raw, kind_raw, is_part_raw = row[0], row[1], row[2], row[3]
        oid_i, name_s, kind_s = as_int(oid_raw), str(name_raw), str(kind_raw)
        if kind_s in ("r", "p") and not bool(is_part_raw):
            table_oids.append(oid_i)
            table_name_by_oid[oid_i] = name_s
            if len(row) > 4 and isinstance(row[4], (int, float)) and row[4] >= 0:
                row_estimates[name_s] = int(row[4])
            if kind_s == "r":
                non_part_oids.append(oid_i)
        elif kind_s in ("v", "m"):
            view_oids.append(oid_i)
            view_seed.append((oid_i, name_s, kind_s == "m"))
        elif kind_s == "f":
            foreign_tables.append(name_s)
    return RelInventory(
        table_oids=table_oids,
        view_oids=view_oids,
        table_name_by_oid=table_name_by_oid,
        view_seed=tuple(view_seed),
        foreign_tables=tuple(sorted(foreign_tables)),
        non_part_table_oids=sorted(non_part_oids),
        table_row_estimates=row_estimates,
    )


def parse_constraints(
    rows: Sequence[ResultRow], table_name_by_oid: dict[int, str]
) -> tuple[tuple[ExclusionConstraintInfo, ...], tuple[FkMetaInfo, ...]]:
    exclusions: list[ExclusionConstraintInfo] = []
    fk_metas: list[FkMetaInfo] = []
    for con_rel_r, cname_r, ctype_r, upd_r, defer_r, cdef_r in rows:
        tname_s, cname_s, ctype_s = table_name_by_oid[as_int(con_rel_r)], str(cname_r), str(ctype_r)
        if ctype_s == "x":
            exclusions.append(
                ExclusionConstraintInfo(table=tname_s, name=cname_s, definition=str(cdef_r))
            )
            continue
        on_upd = _CONFUPD_MAP.get(str(upd_r)) if ctype_s == "f" else None
        if on_upd is not None or bool(defer_r):
            fk_metas.append(
                FkMetaInfo(table=tname_s, name=cname_s, on_update=on_upd, deferrable=bool(defer_r))
            )
    return tuple(exclusions), tuple(fk_metas)


def parse_views(
    view_seed: tuple[tuple[int, str, bool], ...],
    view_def_rows: Sequence[ResultRow],
    view_dep_rows: Sequence[ResultRow],
    table_name_by_oid: dict[int, str],
    *,
    include_definitions: bool,
) -> tuple[ViewInfo, ...]:
    view_def_by_oid = {as_int(void_r): str(vdef_r) for void_r, vdef_r in view_def_rows}
    view_dep_tables: dict[int, set[str]] = defaultdict(set)
    for void_r, ref_oid_r in view_dep_rows:
        view_dep_tables[as_int(void_r)].add(table_name_by_oid[as_int(ref_oid_r)])
    return tuple(
        ViewInfo(
            name=vname_s,
            materialized=is_mat,
            depends_on_tables=tuple(sorted(view_dep_tables.get(void_i, set()))),
            definition=view_def_by_oid.get(void_i) if include_definitions else None,
        )
        for void_i, vname_s, is_mat in view_seed
    )


def parse_attrs_and_serials(
    attr_rows: Sequence[ResultRow],
    serial_rows: Sequence[ResultRow],
    table_name_by_oid: dict[int, str],
) -> tuple[frozenset[tuple[str, str]], frozenset[tuple[str, str]]]:
    attname_map: dict[tuple[int, int], str] = {}
    multidim: set[tuple[str, str]] = set()
    for rel_r, attnum_r, attname_r, ndims_r in attr_rows:
        rel_i, cname_s = as_int(rel_r), str(attname_r)
        attname_map[(rel_i, as_int(attnum_r))] = cname_s
        if as_int(ndims_r) > 1 and rel_i in table_name_by_oid:
            multidim.add((table_name_by_oid[rel_i], cname_s))
    serial_owned = {
        (table_name_by_oid[as_int(rel_r)], attname_map[(as_int(rel_r), as_int(sub_r))])
        for rel_r, sub_r in serial_rows
    }
    return frozenset(serial_owned), frozenset(multidim)


_FALSE = False

_PROKIND_MAP: frozendict[str, RoutineKind] = frozendict(
    {
        "f": RoutineKind.FUNCTION,
        "p": RoutineKind.PROCEDURE,
        "a": RoutineKind.AGGREGATE,
        "w": RoutineKind.WINDOW,
    }
)


class _RowHandle(Protocol):
    def all(self) -> Sequence[ResultRow]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _AuditHandles:
    proc_defs: _RowHandle | None = None
    enums: _RowHandle | None = None
    inh: _RowHandle | None = None
    trgs: _RowHandle | None = None
    cons: _RowHandle | None = None
    pols: _RowHandle | None = None
    serial_deps: _RowHandle | None = None
    attrs: _RowHandle | None = None
    view_defs: _RowHandle | None = None
    view_deps: _RowHandle | None = None


def _enqueue_table_audit(
    pipe: Pipeline, t_oids: list[int]
) -> tuple[_RowHandle, _RowHandle, _RowHandle, _RowHandle, _RowHandle]:
    trg_cls = PgClass.alias("trg_cls")
    trgs = pipe.add(
        select(PgTrigger)
        .columns(
            trg_cls.relname,
            PgTrigger.tgname,
            PgProc.proname,
            func("pg_catalog.pg_get_triggerdef", PgTrigger.oid),
        )
        .join(trg_cls, via=PgTrigger.tgrelid)
        .join(PgProc, via=PgTrigger.tgfoid)
        .where(PgTrigger.tgrelid.in_any(t_oids) & (PgTrigger.tgisinternal == _FALSE))
        .order_by(trg_cls.relname.asc(), PgTrigger.tgname.asc())
    )
    cons = pipe.add(
        select(PgConstraint)
        .columns(
            PgConstraint.conrelid,
            PgConstraint.conname,
            PgConstraint.contype,
            PgConstraint.confupdtype,
            PgConstraint.condeferrable,
            func("pg_catalog.pg_get_constraintdef", PgConstraint.oid),
        )
        .where(PgConstraint.conrelid.in_any(t_oids))
        .order_by(PgConstraint.conname.asc())
    )
    pols = pipe.add(
        select(PgPolicy)
        .columns(PgPolicy.polrelid, PgPolicy.polname)
        .where(PgPolicy.polrelid.in_any(t_oids))
        .order_by(PgPolicy.polname.asc())
    )
    serial_deps = pipe.add(
        select(PgDepend)
        .columns(PgDepend.refobjid, PgDepend.refobjsubid)
        .where(
            PgDepend.refobjid.in_any(t_oids)
            & (PgDepend.deptype == "a")
            & (PgDepend.refobjsubid > 0)
        )
    )
    attrs = pipe.add(
        select(PgAttribute)
        .columns(
            PgAttribute.attrelid, PgAttribute.attnum, PgAttribute.attname, PgAttribute.attndims
        )
        .where(
            PgAttribute.attrelid.in_any(t_oids)
            & (PgAttribute.attnum > 0)
            & (PgAttribute.attisdropped == _FALSE)
        )
    )
    return trgs, cons, pols, serial_deps, attrs


def _enqueue_detail_wave(
    pipe: Pipeline,
    rels: RelInventory,
    def_proc_oids: list[int],
    enum_oids: list[int],
) -> _AuditHandles:
    t_oids, v_oids = rels.table_oids, rels.view_oids
    proc_defs = (
        pipe.add(
            select(PgProc)
            .columns(PgProc.oid, func("pg_catalog.pg_get_functiondef", PgProc.oid))
            .where(PgProc.oid.in_any(def_proc_oids))
        )
        if def_proc_oids
        else None
    )
    enums = (
        pipe.add(
            select(PgEnum)
            .columns(PgEnum.enumtypid, PgEnum.enumlabel)
            .where(PgEnum.enumtypid.in_any(enum_oids))
            .order_by(PgEnum.enumtypid.asc(), PgEnum.enumsortorder.asc())
        )
        if enum_oids
        else None
    )
    inh: _RowHandle | None = None
    if rels.non_part_table_oids:
        parent_cls = PgClass.alias("parent_cls")
        inh = pipe.add(
            select(PgInherits)
            .columns(PgInherits.inhrelid, parent_cls.relname)
            .join(parent_cls, via=PgInherits.inhparent)
            .where(PgInherits.inhrelid.in_any(rels.non_part_table_oids))
        )
    trgs = cons = pols = serial_deps = attrs = None
    if t_oids:
        trgs, cons, pols, serial_deps, attrs = _enqueue_table_audit(pipe, t_oids)
    view_defs = (
        pipe.add(
            select(PgClass)
            .columns(PgClass.oid, func("pg_catalog.pg_get_viewdef", PgClass.oid, lit(True)))
            .where(PgClass.oid.in_any(v_oids))
        )
        if v_oids
        else None
    )
    view_deps = (
        pipe.add(
            select(PgDepend)
            .columns(PgRewrite.ev_class, PgDepend.refobjid)
            .join(PgRewrite)
            .where(PgRewrite.ev_class.in_any(v_oids) & PgDepend.refobjid.in_any(t_oids))
        )
        if v_oids and t_oids
        else None
    )
    return _AuditHandles(
        proc_defs=proc_defs,
        enums=enums,
        inh=inh,
        trgs=trgs,
        cons=cons,
        pols=pols,
        serial_deps=serial_deps,
        attrs=attrs,
        view_defs=view_defs,
        view_deps=view_deps,
    )


def _rows(handle: _RowHandle | None) -> Sequence[ResultRow]:
    return handle.all() if handle is not None else ()


@dataclass(frozen=True, kw_only=True, slots=True)
class _AuditWave1:
    rels: RelInventory
    proc_rows: Sequence[ResultRow]
    ext_names: tuple[str, ...]
    ext_owned_tables: tuple[tuple[str, str], ...]
    enum_names: dict[int, str]
    domains: frozenset[str]
    composites: frozenset[str]


def _build_extras(
    wave1: _AuditWave1,
    handles: _AuditHandles,
    *,
    include_definitions: bool,
) -> CatalogExtras:
    proc_def_by_oid = {as_int(r[0]): str(r[1]) for r in _rows(handles.proc_defs)}
    routines = tuple(
        RoutineInfo(
            name=str(r[1]),
            kind=_PROKIND_MAP.get(str(r[2]), RoutineKind.FUNCTION),
            identity_args=str(r[4] or ""),
            source=str(r[3] or ""),
            definition=proc_def_by_oid.get(as_int(r[0])) if include_definitions else None,
        )
        for r in wave1.proc_rows
    )
    enum_labels: dict[str, list[str]] = defaultdict(list)
    for tid_raw, lbl_raw in _rows(handles.enums):
        enum_labels[wave1.enum_names[as_int(tid_raw)]].append(str(lbl_raw))
    triggers = tuple(
        TriggerInfo(
            name=str(trg_name_r),
            table=str(tname_r),
            function_name=str(fn_name_r),
            definition=str(tdef_r) if (include_definitions and tdef_r is not None) else None,
        )
        for tname_r, trg_name_r, fn_name_r, tdef_r in _rows(handles.trgs)
    )
    tmap = wave1.rels.table_name_by_oid
    exclusions, fk_metas = parse_constraints(_rows(handles.cons), tmap)
    serial_owned, multidim_cols = parse_attrs_and_serials(
        _rows(handles.attrs), _rows(handles.serial_deps), tmap
    )
    return CatalogExtras(
        views=parse_views(
            wave1.rels.view_seed,
            _rows(handles.view_defs),
            _rows(handles.view_deps),
            tmap,
            include_definitions=include_definitions,
        ),
        routines=routines,
        triggers=triggers,
        pg_enums={k: tuple(v) for k, v in sorted(enum_labels.items())},
        pg_domains=wave1.domains,
        pg_composites=wave1.composites,
        inherited_tables=tuple(sorted((tmap[as_int(r[0])], str(r[1])) for r in _rows(handles.inh))),
        foreign_tables=wave1.rels.foreign_tables,
        exclusion_constraints=exclusions,
        rls_policies=tuple(sorted((tmap[as_int(r[0])], str(r[1])) for r in _rows(handles.pols))),
        extensions=wave1.ext_names,
        extension_owned_tables=wave1.ext_owned_tables,
        fk_metas=fk_metas,
        serial_owned_columns=serial_owned,
        multidim_array_columns=multidim_cols,
        table_row_estimates=wave1.rels.table_row_estimates,
    )


async def introspect_catalog_extras(
    conn: Pool | Transaction, schema: str, *, include_definitions: bool = True
) -> CatalogExtras:
    """Read-only pipelined inspection of views, routines, triggers, enums, and blockers."""
    async with conn.pipeline() as pipe:
        h_rels = pipe.add(
            select(PgClass)
            .columns(
                PgClass.oid,
                PgClass.relname,
                PgClass.relkind,
                PgClass.relispartition,
                PgClass.reltuples,
            )
            .join(PgNamespace)
            .where(PgNamespace.nspname == schema)
            .order_by(PgClass.relname.asc())
        )
        h_types = pipe.add(
            select(PgType)
            .columns(PgType.oid, PgType.typname, PgType.typtype)
            .join(PgNamespace)
            .where((PgNamespace.nspname == schema) & PgType.typtype.in_any(["e", "d", "c"]))
            .order_by(PgType.typname.asc())
        )
        h_procs = pipe.add(
            select(PgProc)
            .columns(
                PgProc.oid,
                PgProc.proname,
                PgProc.prokind,
                PgProc.prosrc,
                func("pg_catalog.pg_get_function_identity_arguments", PgProc.oid),
            )
            .join(PgNamespace)
            .where(PgNamespace.nspname == schema)
            .order_by(PgProc.proname.asc())
        )
        h_exts = pipe.add(
            select(PgExtension)
            .columns(PgExtension.oid, PgExtension.extname, PgNamespace.nspname)
            .join(PgNamespace)
            .order_by(PgExtension.extname.asc())
        )
        h_ext_deps = pipe.add(
            select(PgDepend)
            .columns(PgDepend.objid, PgDepend.refobjid)
            .where(PgDepend.deptype == "e")
        )

    ext_rows = h_exts.all()
    ext_owner_by_oid = build_ext_owner_map(ext_rows, h_ext_deps.all())
    user_rels, ext_owned_tables = filter_extension_rels(h_rels.all(), ext_owner_by_oid)
    user_types = [r for r in h_types.all() if as_int(r[0]) not in ext_owner_by_oid]
    proc_rows = [r for r in h_procs.all() if as_int(r[0]) not in ext_owner_by_oid]
    rels = classify_relations(user_rels)
    enum_oids, enum_names, domains, composites = classify_pg_types(
        user_types, set(rels.table_name_by_oid.values()), schema=schema
    )
    ext_names = tuple(str(r[1]) for r in ext_rows if str(r[2]) == schema)
    # `pg_get_functiondef` raises SQLSTATE 42809 on aggregates (`prokind = 'a'`).
    def_proc_oids = (
        [as_int(r[0]) for r in proc_rows if str(r[2]) != "a"] if include_definitions else []
    )
    async with catalog_pipeline(conn) as pipe2:
        handles = _enqueue_detail_wave(pipe2, rels, def_proc_oids, enum_oids)
    wave1 = _AuditWave1(
        rels=rels,
        proc_rows=proc_rows,
        ext_names=ext_names,
        ext_owned_tables=ext_owned_tables,
        enum_names=enum_names,
        domains=domains,
        composites=composites,
    )
    return _build_extras(wave1, handles, include_definitions=include_definitions)


async def discover_required_extensions(
    conn: Pool | Transaction, schemas: Sequence[str]
) -> tuple[str, ...]:
    """Discover required extensions via `pg_depend` (`deptype IN ('n','a')` -> `deptype = 'e'`)."""
    managed = tuple(dict.fromkeys(schemas))
    if not managed:
        return ()
    async with catalog_pipeline(conn) as pipe:
        h_rels = pipe.add(
            select(PgClass)
            .columns(PgClass.oid)
            .join(PgNamespace)
            .where(PgNamespace.nspname.in_any(list(managed)))
        )
        h_procs = pipe.add(
            select(PgProc)
            .columns(PgProc.oid)
            .join(PgNamespace)
            .where(PgNamespace.nspname.in_any(list(managed)))
        )
        h_types = pipe.add(
            select(PgType)
            .columns(PgType.oid)
            .join(PgNamespace)
            .where(PgNamespace.nspname.in_any(list(managed)))
        )
        h_exts = pipe.add(
            select(PgExtension)
            .columns(PgExtension.oid, PgExtension.extname)
            .order_by(PgExtension.extname.asc())
        )
        h_ext_deps = pipe.add(
            select(PgDepend)
            .columns(PgDepend.objid, PgDepend.refobjid)
            .where(PgDepend.deptype == "e")
        )
    ext_owner_by_oid = build_ext_owner_map(h_exts.all(), h_ext_deps.all())
    user_oids = sorted(
        oid
        for oid in (
            *(as_int(r[0]) for r in h_rels.all()),
            *(as_int(r[0]) for r in h_procs.all()),
            *(as_int(r[0]) for r in h_types.all()),
        )
        if oid not in ext_owner_by_oid
    )
    if not user_oids or not ext_owner_by_oid:
        return ()
    dep_rows = await conn.all(
        select(PgDepend)
        .columns(PgDepend.refobjid)
        .where(PgDepend.objid.in_any(user_oids) & PgDepend.deptype.in_any(["n", "a"]))
    )
    required = {
        ext_owner_by_oid[as_int(r[0])]
        for r in dep_rows
        if as_int(r[0]) in ext_owner_by_oid and ext_owner_by_oid[as_int(r[0])] != "plpgsql"
    }
    return tuple(sorted(required))


async def audit_schema(
    conn: Pool | Transaction,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    include_definitions: bool = True,
) -> OnboardingReport:
    """Inspect a live PostgreSQL schema and return a full assimilation readiness report."""
    target_schema = schema or (conn._search_path if isinstance(conn, Pool) else None) or "public"
    managed = tuple(dict.fromkeys(schemas)) if schemas else (target_schema,)
    snap = (
        await introspect_schemas(
            conn, managed, default_schema=target_schema, ignore_tables=ignore_tables
        )
        if len(managed) > 1
        else await introspect_schema(conn, managed[0], ignore_tables=ignore_tables)
    )
    extras = await introspect_catalog_extras(
        conn, target_schema, include_definitions=include_definitions
    )
    cross_fks = await find_live_cross_boundary_fks(conn, managed)
    req_exts = await discover_required_extensions(conn, managed)
    extras = replace(extras, cross_boundary_fks=cross_fks, required_extensions=req_exts)
    return analyze_onboarding(snap, extras, ignore_tables=ignore_tables)


def recover_catalog_objects(
    schema: str, extras: CatalogExtras, migrations_dir: Path | str | None
) -> tuple[Path, ...]:
    """Write non-extension functions, views, matviews, and triggers to the canonical SQL mirror."""
    if migrations_dir is None:
        return ()
    obj_snap = SchemaSnapshot(
        schema=schema,
        tables={},
        functions=tuple(
            FunctionSnapshot(
                schema=schema,
                name=r.name,
                identity_args=r.identity_args,
                definition=r.definition,
            )
            for r in extras.routines
            if r.definition
        ),
        views=tuple(
            ViewSnapshot(
                schema=schema,
                name=v.name,
                materialized=v.materialized,
                definition=v.definition,
            )
            for v in extras.views
            if v.definition
        ),
        triggers=tuple(
            TriggerSnapshot(schema=schema, table=t.table, name=t.name, definition=t.definition)
            for t in extras.triggers
            if t.definition
        ),
    )
    res = sync_object_mirror(obj_snap, migrations_dir, prune=False)
    return tuple(sorted((*res.written, *res.unchanged)))
