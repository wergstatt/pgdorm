from pgdorm.migrate._assimilate._adoption_models import AdoptionImpactWarning, AdoptionMap
from pgdorm.migrate._assimilate._audit import CatalogExtras
from pgdorm.migrate._catalog import SchemaSnapshot, normalize_pg_type
from pgdorm.migrate._plan import expr_referenced_columns
from pgdorm.migrate.enums import PkStrategy


def _detect_trigger_and_view_impacts(
    extras: CatalogExtras,
    affected_tables: set[str],
    warnings: list[AdoptionImpactWarning],
) -> None:
    for trg in extras.triggers:
        if trg.table in affected_tables:
            warnings.append(
                AdoptionImpactWarning(
                    object_kind="trigger",
                    object_name=trg.name,
                    table=trg.table,
                    referenced_old=trg.table,
                    detail=(
                        f"Trigger {trg.name!r} on {trg.table!r} calls {trg.function_name}(); "
                        "verify trigger body against renamed table/columns."
                    ),
                    definition=trg.definition,
                )
            )
    for view in extras.views:
        hit_tables = sorted(t for t in view.depends_on_tables if t in affected_tables)
        if hit_tables:
            kind_lbl = "materialized_view" if view.materialized else "view"
            warnings.append(
                AdoptionImpactWarning(
                    object_kind=kind_lbl,
                    object_name=view.name,
                    table=hit_tables[0],
                    referenced_old=", ".join(hit_tables),
                    detail=(
                        f"{kind_lbl.replace('_', ' ').title()} {view.name!r} depends on "
                        f"renamed table(s) {', '.join(hit_tables)}; recreate in external TX if "
                        "column types or definitions change."
                    ),
                    definition=view.definition,
                )
            )


def _detect_routine_and_check_impacts(
    live: SchemaSnapshot,
    extras: CatalogExtras,
    renamed_tables: dict[str, str],
    renamed_cols_by_table: dict[str, dict[str, str]],
    warnings: list[AdoptionImpactWarning],
) -> None:
    watched_idents = set(renamed_tables) | {
        old_c for cmap in renamed_cols_by_table.values() for old_c in cmap
    }
    if watched_idents:
        for rt in extras.routines:
            hits = sorted(expr_referenced_columns(rt.source, watched_idents))
            if hits:
                warnings.append(
                    AdoptionImpactWarning(
                        object_kind=rt.kind,
                        object_name=rt.name,
                        table=None,
                        referenced_old=", ".join(hits),
                        detail=(
                            f"{rt.kind.title()} {rt.name!r} body references renamed "
                            f"identifier(s) {', '.join(hits)}; update routine SQL manually."
                        ),
                        definition=rt.definition,
                    )
                )
    for src, cmap in sorted(renamed_cols_by_table.items()):
        tbl = live.tables.get(src)
        if tbl is None:
            continue
        old_set = set(cmap)
        for chk in tbl.checks:
            hits = sorted(expr_referenced_columns(chk.expr_sql, old_set))
            if hits:
                warnings.append(
                    AdoptionImpactWarning(
                        object_kind="check",
                        object_name=chk.name,
                        table=src,
                        referenced_old=", ".join(hits),
                        detail=(
                            f"CHECK {chk.name!r} on {src!r} references renamed column(s) "
                            f"{', '.join(hits)}."
                        ),
                    )
                )


def _detect_demoted_pk_fk_impacts(
    live: SchemaSnapshot,
    demoted_pk_tables: set[str],
    warnings: list[AdoptionImpactWarning],
) -> None:
    if not demoted_pk_tables:
        return
    for tname, tbl in sorted(live.tables.items()):
        for fk in tbl.foreign_keys:
            if (fk.ref_schema or live.schema) == live.schema and fk.ref_table in demoted_pk_tables:
                warnings.append(
                    AdoptionImpactWarning(
                        object_kind="foreign_key",
                        object_name=fk.name,
                        table=tname,
                        referenced_old=f"{fk.ref_table}({', '.join(fk.ref_columns)})",
                        detail=(
                            f"FK {fk.name!r} on {tname!r} references demoted PK of "
                            f"{fk.ref_table!r}; ensure UNIQUE constraint exists before "
                            "dropping old PK."
                        ),
                    )
                )


def _is_varchar_type(pg_type: str) -> bool:
    norm = normalize_pg_type(pg_type)
    return norm == "character varying" or norm.startswith("character varying(")


def _check_table_view_widenings(
    src: str,
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    views_by_col: dict[tuple[str, str | None], list[str]],
    warnings: list[AdoptionImpactWarning],
) -> None:
    tm = adoption.tables.get(src)
    target_tbl = tm.target if tm is not None else src
    des_tbl = desired.tables.get(target_tbl)
    if des_tbl is None:
        return
    des_cols = des_tbl.column_map()
    for col in live.tables[src].columns:
        target_col = tm.columns.get(col.name, col.name) if tm is not None else col.name
        des_col = des_cols.get(target_col)
        if not _is_varchar_type(col.pg_type) or des_col is None:
            continue
        if normalize_pg_type(des_col.pg_type) != "text":
            continue
        hit_views = sorted(
            set(views_by_col.get((src, col.name), ())) | set(views_by_col.get((src, None), ()))
        )
        if hit_views:
            warnings.append(
                AdoptionImpactWarning(
                    object_kind="view",
                    object_name=", ".join(hit_views),
                    table=src,
                    referenced_old=f"{src}.{col.name}",
                    detail=(
                        f"Skipped cosmetic {col.pg_type} -> text widening on "
                        f"{target_tbl}.{target_col} because dependent view(s) "
                        f"{', '.join(hit_views)} reference it; recreate views to widen."
                    ),
                )
            )


def _detect_view_blocked_type_widenings(
    live: SchemaSnapshot,
    desired: SchemaSnapshot | None,
    adoption: AdoptionMap,
    warnings: list[AdoptionImpactWarning],
) -> None:
    if desired is None or not live.view_dependencies:
        return
    views_by_col: dict[tuple[str, str | None], list[str]] = {}
    for vd in live.view_dependencies:
        views_by_col.setdefault((vd.table_name, vd.column_name), []).append(vd.view_name)
    skip = adoption.ignore_tables | adoption.drop_tables
    for src in sorted(live.tables):
        if src not in skip:
            _check_table_view_widenings(src, live, desired, adoption, views_by_col, warnings)


def detect_rename_impacts(
    adoption: AdoptionMap,
    live: SchemaSnapshot,
    extras: CatalogExtras,
    *,
    desired: SchemaSnapshot | None = None,
) -> tuple[AdoptionImpactWarning, ...]:
    """Identify views, triggers, routines, CHECKs, and FKs affected by planned renames."""
    renamed_tables = {src: tm.target for src, tm in adoption.tables.items() if tm.target != src}
    renamed_cols_by_table = {
        src: {old: new for old, new in tm.columns.items() if old != new}
        for src, tm in adoption.tables.items()
        if any(old != new for old, new in tm.columns.items())
    }
    demoted_pk_tables = {
        src
        for src, tm in adoption.tables.items()
        if tm.pk_strategy is PkStrategy.ADD_SURROGATE
        and src in live.tables
        and any(c.primary_key for c in live.tables[src].columns)
    }
    warnings: list[AdoptionImpactWarning] = []
    _detect_trigger_and_view_impacts(
        extras, set(renamed_tables) | set(renamed_cols_by_table), warnings
    )
    _detect_routine_and_check_impacts(live, extras, renamed_tables, renamed_cols_by_table, warnings)
    _detect_demoted_pk_fk_impacts(live, demoted_pk_tables, warnings)
    _detect_view_blocked_type_widenings(live, desired, adoption, warnings)
    return tuple(warnings)
