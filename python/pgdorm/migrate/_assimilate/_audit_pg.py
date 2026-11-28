from collections import defaultdict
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
    introspect_schema,
)
from pgdorm.query import func, lit, select
from pgdorm.runtime import Pool, Transaction

_FALSE = False
_PROKIND_MAP: dict[str, Literal["function", "procedure", "aggregate", "window"]] = {
    "f": "function",
    "p": "procedure",
    "a": "aggregate",
    "w": "window",
}
_CONFUPD_MAP: dict[str, str] = {
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}


async def introspect_catalog_extras(
    conn: Pool | Transaction,
    schema: str,
    *,
    include_definitions: bool = True,
) -> CatalogExtras:
    """Read-only pipelined inspection of views, routines, triggers, enums, and blockers."""
    parent_cls = PgClass.alias("parent_cls")
    trg_cls = PgClass.alias("trg_cls")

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
            .columns(
                PgProc.oid,
                PgProc.proname,
                PgProc.prokind,
                PgProc.prosrc,
            )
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

    rel_rows = h_rels.all()
    type_rows = h_types.all()
    proc_rows = h_procs.all()
    ext_names = tuple(str(r[0]) for r in h_exts.all())

    table_oids: list[int] = []
    view_oids: list[int] = []
    table_name_by_oid: dict[int, str] = {}
    view_info_seed: list[tuple[int, str, bool]] = []
    foreign_tables: list[str] = []
    non_part_table_oids: set[int] = set()

    for oid_raw, name_raw, kind_raw, is_part_raw in rel_rows:
        oid_i = as_int(oid_raw)
        name_s = str(name_raw)
        kind_s = str(kind_raw)
        if kind_s in ("r", "p") and not bool(is_part_raw):
            table_oids.append(oid_i)
            table_name_by_oid[oid_i] = name_s
            if kind_s == "r":
                non_part_table_oids.add(oid_i)
        elif kind_s in ("v", "m"):
            view_oids.append(oid_i)
            view_info_seed.append((oid_i, name_s, kind_s == "m"))
        elif kind_s == "f":
            foreign_tables.append(name_s)

    enum_type_oids: list[int] = []
    enum_name_by_oid: dict[int, str] = {}
    domains: set[str] = set()
    composites: set[str] = set()
    table_names_set = set(table_name_by_oid.values())
    for toid_raw, tname_raw, tty_raw in type_rows:
        toid_i = as_int(toid_raw)
        tname_s = str(tname_raw)
        tty_s = str(tty_raw)
        if tty_s == "e":
            enum_type_oids.append(toid_i)
            enum_name_by_oid[toid_i] = tname_s
        elif tty_s == "d":
            domains.add(tname_s)
        elif tty_s == "c" and tname_s not in table_names_set and not tname_s.startswith("_"):
            composites.add(tname_s)

    # `pg_get_functiondef` raises SQLSTATE 42809 on aggregates (`prokind = 'a'`).
    def_proc_oids = (
        [as_int(r[0]) for r in proc_rows if str(r[2]) != "a"] if include_definitions else []
    )

    # Wave 2: triggers, views + deps, inheritance, exclusions, FK meta, policies, enums, serials.
    enum_labels: dict[str, list[str]] = defaultdict(list)
    triggers: list[TriggerInfo] = []
    views: list[ViewInfo] = []
    inherited: list[tuple[str, str]] = []
    exclusions: list[ExclusionConstraintInfo] = []
    fk_metas: list[FkMetaInfo] = []
    rls_policies: list[tuple[str, str]] = []
    serial_owned: set[tuple[str, str]] = set()
    multidim_cols: set[tuple[str, str]] = set()

    async with conn.pipeline() as pipe2:
        h_proc_defs = (
            pipe2.add(
                select(PgProc)
                .columns(PgProc.oid, func("pg_catalog.pg_get_functiondef", PgProc.oid))
                .where(PgProc.oid.in_any(def_proc_oids))
            )
            if def_proc_oids
            else None
        )
        h_enums = (
            pipe2.add(
                select(PgEnum)
                .columns(PgEnum.enumtypid, PgEnum.enumlabel)
                .where(PgEnum.enumtypid.in_any(enum_type_oids))
                .order_by(PgEnum.enumtypid.asc(), PgEnum.enumsortorder.asc())
            )
            if enum_type_oids
            else None
        )
        h_trgs = (
            pipe2.add(
                select(PgTrigger)
                .columns(
                    trg_cls.relname,
                    PgTrigger.tgname,
                    PgProc.proname,
                    func("pg_catalog.pg_get_triggerdef", PgTrigger.oid),
                )
                .join(trg_cls, via=PgTrigger.tgrelid)
                .join(PgProc, via=PgTrigger.tgfoid)
                .where(PgTrigger.tgrelid.in_any(table_oids) & (PgTrigger.tgisinternal == _FALSE))
                .order_by(trg_cls.relname.asc(), PgTrigger.tgname.asc())
            )
            if table_oids
            else None
        )
        h_inh = (
            pipe2.add(
                select(PgInherits)
                .columns(PgInherits.inhrelid, parent_cls.relname)
                .join(parent_cls, via=PgInherits.inhparent)
                .where(PgInherits.inhrelid.in_any(sorted(non_part_table_oids)))
            )
            if non_part_table_oids
            else None
        )
        h_cons = (
            pipe2.add(
                select(PgConstraint)
                .columns(
                    PgConstraint.conrelid,
                    PgConstraint.conname,
                    PgConstraint.contype,
                    PgConstraint.confupdtype,
                    PgConstraint.condeferrable,
                    func("pg_catalog.pg_get_constraintdef", PgConstraint.oid),
                )
                .where(PgConstraint.conrelid.in_any(table_oids))
                .order_by(PgConstraint.conname.asc())
            )
            if table_oids
            else None
        )
        h_pols = (
            pipe2.add(
                select(PgPolicy)
                .columns(PgPolicy.polrelid, PgPolicy.polname)
                .where(PgPolicy.polrelid.in_any(table_oids))
                .order_by(PgPolicy.polname.asc())
            )
            if table_oids
            else None
        )
        h_view_defs = (
            pipe2.add(
                select(PgClass)
                .columns(PgClass.oid, func("pg_catalog.pg_get_viewdef", PgClass.oid, lit(True)))
                .where(PgClass.oid.in_any(view_oids))
            )
            if view_oids
            else None
        )
        h_view_deps = (
            pipe2.add(
                select(PgDepend)
                .columns(PgRewrite.ev_class, PgDepend.refobjid)
                .join(PgRewrite)
                .where(PgRewrite.ev_class.in_any(view_oids) & PgDepend.refobjid.in_any(table_oids))
            )
            if view_oids and table_oids
            else None
        )
        h_serial_deps = (
            pipe2.add(
                select(PgDepend)
                .columns(PgDepend.refobjid, PgDepend.refobjsubid)
                .where(
                    PgDepend.refobjid.in_any(table_oids)
                    & (PgDepend.deptype == "a")
                    & (PgDepend.refobjsubid > 0)
                )
            )
            if table_oids
            else None
        )
        h_attrs = (
            pipe2.add(
                select(PgAttribute)
                .columns(
                    PgAttribute.attrelid,
                    PgAttribute.attnum,
                    PgAttribute.attname,
                    PgAttribute.attndims,
                )
                .where(
                    PgAttribute.attrelid.in_any(table_oids)
                    & (PgAttribute.attnum > 0)
                    & (PgAttribute.attisdropped == _FALSE)
                )
            )
            if table_oids
            else None
        )

    proc_def_by_oid: dict[int, str] = {}
    if h_proc_defs is not None:
        for poid_r, pdef_r in h_proc_defs.all():
            if pdef_r is not None:
                proc_def_by_oid[as_int(poid_r)] = str(pdef_r)

    routines = tuple(
        RoutineInfo(
            name=str(r[1]),
            kind=_PROKIND_MAP.get(str(r[2]), "function"),
            source=str(r[3] or ""),
            definition=proc_def_by_oid.get(as_int(r[0])) if include_definitions else None,
        )
        for r in proc_rows
    )

    if h_enums is not None:
        for tid_raw, lbl_raw in h_enums.all():
            enum_labels[enum_name_by_oid[as_int(tid_raw)]].append(str(lbl_raw))

    if h_trgs is not None:
        for tname_r, trg_name_r, fn_name_r, tdef_r in h_trgs.all():
            triggers.append(
                TriggerInfo(
                    name=str(trg_name_r),
                    table=str(tname_r),
                    function_name=str(fn_name_r),
                    definition=str(tdef_r)
                    if (include_definitions and tdef_r is not None)
                    else None,
                )
            )

    if h_inh is not None:
        for rel_r, par_name_r in h_inh.all():
            inherited.append((table_name_by_oid[as_int(rel_r)], str(par_name_r)))

    if h_cons is not None:
        for con_rel_r, cname_r, ctype_r, upd_r, defer_r, cdef_r in h_cons.all():
            tname_s = table_name_by_oid[as_int(con_rel_r)]
            if str(ctype_r) == "x":
                exclusions.append(
                    ExclusionConstraintInfo(
                        table=tname_s, name=str(cname_r), definition=str(cdef_r)
                    )
                )
            else:
                on_upd = _CONFUPD_MAP.get(str(upd_r)) if str(ctype_r) == "f" else None
                if on_upd is not None or bool(defer_r):
                    fk_metas.append(
                        FkMetaInfo(
                            table=tname_s,
                            name=str(cname_r),
                            on_update=on_upd,
                            deferrable=bool(defer_r),
                        )
                    )

    if h_pols is not None:
        for rel_r, pname_r in h_pols.all():
            rls_policies.append((table_name_by_oid[as_int(rel_r)], str(pname_r)))

    view_def_by_oid: dict[int, str] = {}
    if h_view_defs is not None:
        for void_r, vdef_r in h_view_defs.all():
            view_def_by_oid[as_int(void_r)] = str(vdef_r)

    view_dep_tables: dict[int, set[str]] = defaultdict(set)
    if h_view_deps is not None:
        for void_r, ref_oid_r in h_view_deps.all():
            view_dep_tables[as_int(void_r)].add(table_name_by_oid[as_int(ref_oid_r)])

    for void_i, vname_s, is_mat in view_info_seed:
        views.append(
            ViewInfo(
                name=vname_s,
                materialized=is_mat,
                depends_on_tables=tuple(sorted(view_dep_tables.get(void_i, set()))),
                definition=view_def_by_oid.get(void_i) if include_definitions else None,
            )
        )

    attname_map: dict[tuple[int, int], str] = {}
    if h_attrs is not None:
        for rel_r, attnum_r, attname_r, ndims_r in h_attrs.all():
            rel_i = as_int(rel_r)
            cname_s = str(attname_r)
            attname_map[(rel_i, as_int(attnum_r))] = cname_s
            if as_int(ndims_r) > 1 and rel_i in table_name_by_oid:
                multidim_cols.add((table_name_by_oid[rel_i], cname_s))

    if h_serial_deps is not None:
        for rel_r, sub_r in h_serial_deps.all():
            rel_i = as_int(rel_r)
            serial_owned.add((table_name_by_oid[rel_i], attname_map[(rel_i, as_int(sub_r))]))

    return CatalogExtras(
        views=tuple(views),
        routines=routines,
        triggers=tuple(triggers),
        pg_enums={k: tuple(v) for k, v in sorted(enum_labels.items())},
        pg_domains=frozenset(domains),
        pg_composites=frozenset(composites),
        inherited_tables=tuple(sorted(inherited)),
        foreign_tables=tuple(sorted(foreign_tables)),
        exclusion_constraints=tuple(exclusions),
        rls_policies=tuple(sorted(rls_policies)),
        extensions=ext_names,
        fk_metas=tuple(fk_metas),
        serial_owned_columns=frozenset(serial_owned),
        multidim_array_columns=frozenset(multidim_cols),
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
