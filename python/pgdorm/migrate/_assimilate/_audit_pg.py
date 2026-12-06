from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pgdorm.migrate._assimilate._audit import (
    CatalogExtras,
    RoutineInfo,
    TriggerInfo,
)
from pgdorm.migrate._assimilate._audit_pg_parse import (
    RelInventory,
    classify_relations,
    parse_attrs_and_serials,
    parse_constraints,
    parse_views,
)
from pgdorm.migrate._catalog import (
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
    as_int,
    build_ext_owner_map,
    catalog_pipeline,
    classify_pg_types,
    filter_extension_rels,
)
from pgdorm.migrate.enums import RoutineKind as _RK
from pgdorm.query import ResultRow, func, lit, select
from pgdorm.runtime import Pipeline, Pool, Transaction

_FALSE = False
_PROKIND_MAP: frozendict[str, _RK] = frozendict(
    {"f": _RK.FUNCTION, "p": _RK.PROCEDURE, "a": _RK.AGGREGATE, "w": _RK.WINDOW}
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
            kind=_PROKIND_MAP.get(str(r[2]), _RK.FUNCTION),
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
