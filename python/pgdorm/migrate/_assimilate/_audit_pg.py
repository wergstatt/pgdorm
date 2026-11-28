from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm.migrate._assimilate._audit import (
    CatalogExtras,
    ExclusionConstraintInfo,
    FkMetaInfo,
    OnboardingReport,
    RoutineInfo,
    TriggerInfo,
    ViewInfo,
    analyze_onboarding,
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
    catalog_pipeline,
    introspect_schema,
)
from pgdorm.query import ResultRow, func, lit, select
from pgdorm.runtime import PipeHandle, Pipeline, Pool, Transaction

_FALSE = False
_PROKIND_MAP: frozendict[str, Literal["function", "procedure", "aggregate", "window"]] = frozendict(
    {"f": "function", "p": "procedure", "a": "aggregate", "w": "window"}
)
_CONFUPD_MAP: frozendict[str, str] = frozendict(
    {"r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _RelInventory:
    table_oids: list[int]
    view_oids: list[int]
    table_name_by_oid: dict[int, str]
    view_seed: tuple[tuple[int, str, bool], ...]
    foreign_tables: tuple[str, ...]
    non_part_table_oids: list[int]


def _classify_relations(rel_rows: Sequence[ResultRow]) -> _RelInventory:
    table_oids: list[int] = []
    view_oids: list[int] = []
    table_name_by_oid: dict[int, str] = {}
    view_seed: list[tuple[int, str, bool]] = []
    foreign_tables: list[str] = []
    non_part_oids: list[int] = []
    for oid_raw, name_raw, kind_raw, is_part_raw in rel_rows:
        oid_i, name_s, kind_s = as_int(oid_raw), str(name_raw), str(kind_raw)
        if kind_s in ("r", "p") and not bool(is_part_raw):
            table_oids.append(oid_i)
            table_name_by_oid[oid_i] = name_s
            if kind_s == "r":
                non_part_oids.append(oid_i)
        elif kind_s in ("v", "m"):
            view_oids.append(oid_i)
            view_seed.append((oid_i, name_s, kind_s == "m"))
        elif kind_s == "f":
            foreign_tables.append(name_s)
    return _RelInventory(
        table_oids=table_oids,
        view_oids=view_oids,
        table_name_by_oid=table_name_by_oid,
        view_seed=tuple(view_seed),
        foreign_tables=tuple(sorted(foreign_tables)),
        non_part_table_oids=sorted(non_part_oids),
    )


def _classify_types(
    type_rows: Sequence[ResultRow], table_names: set[str]
) -> tuple[list[int], dict[int, str], frozenset[str], frozenset[str]]:
    enum_oids: list[int] = []
    enum_names: dict[int, str] = {}
    domains: set[str] = set()
    composites: set[str] = set()
    for toid_raw, tname_raw, tty_raw in type_rows:
        toid_i, tname_s, tty_s = as_int(toid_raw), str(tname_raw), str(tty_raw)
        if tty_s == "e":
            enum_oids.append(toid_i)
            enum_names[toid_i] = tname_s
        elif tty_s == "d":
            domains.add(tname_s)
        elif tty_s == "c" and tname_s not in table_names and not tname_s.startswith("_"):
            composites.add(tname_s)
    return enum_oids, enum_names, frozenset(domains), frozenset(composites)


def _parse_constraints(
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


def _parse_views(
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


def _parse_attrs_and_serials(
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


def _enqueue_wave2(
    pipe: Pipeline,
    rels: _RelInventory,
    def_proc_oids: list[int],
    enum_oids: list[int],
) -> dict[str, PipeHandle[ResultRow]]:
    h: dict[str, PipeHandle[ResultRow]] = {}
    t_oids, v_oids = rels.table_oids, rels.view_oids
    if def_proc_oids:
        h["proc_defs"] = pipe.add(
            select(PgProc)
            .columns(PgProc.oid, func("pg_catalog.pg_get_functiondef", PgProc.oid))
            .where(PgProc.oid.in_any(def_proc_oids))
        )
    if enum_oids:
        h["enums"] = pipe.add(
            select(PgEnum)
            .columns(PgEnum.enumtypid, PgEnum.enumlabel)
            .where(PgEnum.enumtypid.in_any(enum_oids))
            .order_by(PgEnum.enumtypid.asc(), PgEnum.enumsortorder.asc())
        )
    if rels.non_part_table_oids:
        parent_cls = PgClass.alias("parent_cls")
        h["inh"] = pipe.add(
            select(PgInherits)
            .columns(PgInherits.inhrelid, parent_cls.relname)
            .join(parent_cls, via=PgInherits.inhparent)
            .where(PgInherits.inhrelid.in_any(rels.non_part_table_oids))
        )
    if t_oids:
        trg_cls = PgClass.alias("trg_cls")
        h["trgs"] = pipe.add(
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
        h["cons"] = pipe.add(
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
        h["pols"] = pipe.add(
            select(PgPolicy)
            .columns(PgPolicy.polrelid, PgPolicy.polname)
            .where(PgPolicy.polrelid.in_any(t_oids))
            .order_by(PgPolicy.polname.asc())
        )
        h["serial_deps"] = pipe.add(
            select(PgDepend)
            .columns(PgDepend.refobjid, PgDepend.refobjsubid)
            .where(
                PgDepend.refobjid.in_any(t_oids)
                & (PgDepend.deptype == "a")
                & (PgDepend.refobjsubid > 0)
            )
        )
        h["attrs"] = pipe.add(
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
    if v_oids:
        h["view_defs"] = pipe.add(
            select(PgClass)
            .columns(PgClass.oid, func("pg_catalog.pg_get_viewdef", PgClass.oid, lit(True)))
            .where(PgClass.oid.in_any(v_oids))
        )
    if v_oids and t_oids:
        h["view_deps"] = pipe.add(
            select(PgDepend)
            .columns(PgRewrite.ev_class, PgDepend.refobjid)
            .join(PgRewrite)
            .where(PgRewrite.ev_class.in_any(v_oids) & PgDepend.refobjid.in_any(t_oids))
        )
    return h


def _rows(handles: dict[str, PipeHandle[ResultRow]], key: str) -> list[ResultRow]:
    handle = handles.get(key)
    return handle.all() if handle is not None else []


def _build_extras(
    rels: _RelInventory,
    proc_rows: Sequence[ResultRow],
    ext_names: tuple[str, ...],
    enum_names: dict[int, str],
    domains: frozenset[str],
    composites: frozenset[str],
    w2: dict[str, PipeHandle[ResultRow]],
    *,
    include_definitions: bool,
) -> CatalogExtras:
    proc_def_by_oid = {as_int(r[0]): str(r[1]) for r in _rows(w2, "proc_defs")}
    routines = tuple(
        RoutineInfo(
            name=str(r[1]),
            kind=_PROKIND_MAP.get(str(r[2]), "function"),
            source=str(r[3] or ""),
            definition=proc_def_by_oid.get(as_int(r[0])) if include_definitions else None,
        )
        for r in proc_rows
    )
    enum_labels: dict[str, list[str]] = defaultdict(list)
    for tid_raw, lbl_raw in _rows(w2, "enums"):
        enum_labels[enum_names[as_int(tid_raw)]].append(str(lbl_raw))
    triggers = tuple(
        TriggerInfo(
            name=str(trg_name_r),
            table=str(tname_r),
            function_name=str(fn_name_r),
            definition=str(tdef_r) if (include_definitions and tdef_r is not None) else None,
        )
        for tname_r, trg_name_r, fn_name_r, tdef_r in _rows(w2, "trgs")
    )
    tmap = rels.table_name_by_oid
    exclusions, fk_metas = _parse_constraints(_rows(w2, "cons"), tmap)
    serial_owned, multidim_cols = _parse_attrs_and_serials(
        _rows(w2, "attrs"), _rows(w2, "serial_deps"), tmap
    )
    return CatalogExtras(
        views=_parse_views(
            rels.view_seed,
            _rows(w2, "view_defs"),
            _rows(w2, "view_deps"),
            tmap,
            include_definitions=include_definitions,
        ),
        routines=routines,
        triggers=triggers,
        pg_enums={k: tuple(v) for k, v in sorted(enum_labels.items())},
        pg_domains=domains,
        pg_composites=composites,
        inherited_tables=tuple(sorted((tmap[as_int(r[0])], str(r[1])) for r in _rows(w2, "inh"))),
        foreign_tables=rels.foreign_tables,
        exclusion_constraints=exclusions,
        rls_policies=tuple(sorted((tmap[as_int(r[0])], str(r[1])) for r in _rows(w2, "pols"))),
        extensions=ext_names,
        fk_metas=fk_metas,
        serial_owned_columns=serial_owned,
        multidim_array_columns=multidim_cols,
    )


async def introspect_catalog_extras(
    conn: Pool | Transaction, schema: str, *, include_definitions: bool = True
) -> CatalogExtras:
    """Read-only pipelined inspection of views, routines, triggers, enums, and blockers."""
    async with conn.pipeline() as pipe:
        h_rels = pipe.add(
            select(PgClass)
            .columns(PgClass.oid, PgClass.relname, PgClass.relkind, PgClass.relispartition)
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
            .columns(PgProc.oid, PgProc.proname, PgProc.prokind, PgProc.prosrc)
            .join(PgNamespace)
            .where(PgNamespace.nspname == schema)
            .order_by(PgProc.proname.asc())
        )
        h_exts = pipe.add(
            select(PgExtension)
            .columns(PgExtension.extname)
            .join(PgNamespace)
            .where(PgNamespace.nspname == schema)
            .order_by(PgExtension.extname.asc())
        )

    rels = _classify_relations(h_rels.all())
    enum_oids, enum_names, domains, composites = _classify_types(
        h_types.all(), set(rels.table_name_by_oid.values())
    )
    proc_rows = h_procs.all()
    ext_names = tuple(str(r[0]) for r in h_exts.all())
    # `pg_get_functiondef` raises SQLSTATE 42809 on aggregates (`prokind = 'a'`).
    def_proc_oids = (
        [as_int(r[0]) for r in proc_rows if str(r[2]) != "a"] if include_definitions else []
    )
    async with catalog_pipeline(conn) as pipe2:
        w2 = _enqueue_wave2(pipe2, rels, def_proc_oids, enum_oids)

    return _build_extras(
        rels,
        proc_rows,
        ext_names,
        enum_names,
        domains,
        composites,
        w2,
        include_definitions=include_definitions,
    )


async def audit_schema(
    conn: Pool | Transaction,
    *,
    schema: str | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    include_definitions: bool = True,
) -> OnboardingReport:
    """Inspect a live PostgreSQL 18+ schema and return a full assimilation readiness report."""
    target_schema = schema or (conn._search_path if isinstance(conn, Pool) else None) or "public"
    snap = await introspect_schema(conn, target_schema, ignore_tables=ignore_tables)
    extras = await introspect_catalog_extras(
        conn, target_schema, include_definitions=include_definitions
    )
    return analyze_onboarding(snap, extras, ignore_tables=ignore_tables)
