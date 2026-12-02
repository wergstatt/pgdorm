from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate._adoption import (
    AdoptionMap,
    ScaffoldMode,
    TableMapping,
    suggest_adoption_map,
)
from pgdorm.migrate._assimilate._audit import _is_fk_covered_in_snapshot
from pgdorm.migrate._assimilate._codegen_constraints import (
    ON_DELETE_MAP,
    classify_table_fks,
    format_tuple_literal,
    render_table_constraints,
)
from pgdorm.migrate._assimilate._codegen_enums import (
    AssimilatedEnumInfo,
    collect_referenced_enums,
    render_assimilated_enums,
    validate_bind_table_names,
)
from pgdorm.migrate._assimilate._codegen_project import (
    ScaffoldProjection,
    build_scaffold_projection,
    snake_to_pascal,
)
from pgdorm.migrate._assimilate._codegen_types import (
    map_pg_type,
    needs_strict_pk_off,
    render_adoption_map,
    render_default_arg,
    render_type_table_enum,
)
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    FkSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    normalize_pg_type,
)

__all__ = ["ScaffoldResult", "scaffold_models", "snake_to_pascal"]


@dataclass(frozen=True, kw_only=True, slots=True)
class ScaffoldResult:
    """Generated compliant Python 3.15+ `pgdorm` models and paired `AdoptionMap`."""

    code: str
    adoption_map: AdoptionMap
    table_names: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _build_class_header(
    tbl: TableSnapshot,
    *,
    cls_name: str,
    src: str,
    is_tt: bool,
    bind_mode: bool,
    preserved_constraints: tuple[str, ...],
    type_table_rows: Mapping[str, Sequence[tuple[str, str]]],
    imports: set[str],
    warnings: list[str],
    blocks: list[str],
) -> tuple[str, str | None]:
    header_kwargs: list[str] = []
    pk_py_override: str | None = None
    if is_tt:
        pk_cols = [c for c in tbl.columns if c.primary_key]
        pk_pg = pk_cols[0].pg_type if pk_cols else "integer"
        enum_cls, enum_block, codes_arg, pk_py_override = render_type_table_enum(
            cls_name, pk_pg, type_table_rows.get(src, ()), imports, warnings, src
        )
        blocks.append(enum_block)
        base_cls = "pg.TypeTable"
        header_kwargs.append(f"enum={enum_cls}")
        if codes_arg is not None:
            header_kwargs.append(codes_arg)
    else:
        base_cls = "pg.Table"

    if bind_mode and needs_strict_pk_off(tbl, is_type_table=is_tt):
        header_kwargs.append("strict_pk=False")
    if preserved_constraints:
        pc_lit = format_tuple_literal([repr(c) for c in sorted(preserved_constraints)])
        header_kwargs.append(f"preserved_constraints={pc_lit}")
    if tbl.partition_by is not None:
        strat = tbl.partition_by.strategy.lower()
        pcols = ", ".join(repr(c) for c in tbl.partition_by.columns)
        header_kwargs.append(f"partition_by=pg.PartitionBy.{strat}({pcols})")

    return f"class {cls_name}({', '.join([base_cls, *header_kwargs])}):", pk_py_override


def _render_inline_fk_rhs(
    tbl: TableSnapshot,
    col: ColumnSnapshot,
    fk: FkSnapshot,
    cls_by_target: Mapping[str, str],
    *,
    bind_mode: bool,
) -> str:
    fk_args = [f"{cls_by_target[fk.ref_table]}.{fk.ref_columns[0]}"]
    on_del = ON_DELETE_MAP.get(fk.on_delete or "")
    if on_del and on_del != "no_action":
        fk_args.append(f"on_delete={on_del!r}")
    if bind_mode and not _is_fk_covered_in_snapshot(tbl, fk.columns):
        fk_args.append("auto_index=False")
    if col.nullable:
        fk_args.append("default=None")
    return f"pg.fk({', '.join(fk_args)})"


def _render_column_rhs(
    tbl: TableSnapshot,
    col: ColumnSnapshot,
    *,
    mapping: TableMapping,
    multi_pk: bool,
    has_temporal_pk: bool,
    inline_fk: FkSnapshot | None,
    cls_by_target: Mapping[str, str],
    bind_mode: bool,
    imports: set[str],
) -> str:
    if col.generated_expr is not None:
        gen_mode = "stored" if col.generated_stored else "virtual"
        return f"pg.generated({col.generated_expr!r}, mode={gen_mode!r})"
    if col.primary_key and not multi_pk and not has_temporal_pk:
        def_arg = render_default_arg(
            col,
            migrate_serial_to_identity=mapping.migrate_serial_to_identity,
            migrate_uuid_to_uuidv7=mapping.migrate_uuid_to_uuidv7,
            imports=imports,
        )
        return f"pg.pk(default={def_arg})" if def_arg else "pg.pk()"
    if inline_fk is not None:
        return _render_inline_fk_rhs(tbl, col, inline_fk, cls_by_target, bind_mode=bind_mode)
    col_args: list[str] = []
    def_arg = render_default_arg(
        col,
        migrate_serial_to_identity=mapping.migrate_serial_to_identity,
        imports=imports,
    )
    if def_arg:
        col_args.append(f"default={def_arg}")
    elif col.nullable:
        col_args.append("default=None")
    return f"pg.col({', '.join(col_args)})"


def _render_enum_col_line(col: ColumnSnapshot, enum_info: AssimilatedEnumInfo) -> str:
    ann_ty = f"{enum_info.enum_cls_name} | None" if col.nullable else enum_info.enum_cls_name
    fk_args = [f"{enum_info.cls_name}.{enum_info.pk_col_name}"]
    if col.nullable:
        fk_args.append("default=None")
    return f"    {col.name}: pg.Col[{ann_ty}] = pg.fk({', '.join(fk_args)})"


def _render_table_block(
    target: str,
    proj: ScaffoldProjection,
    *,
    schema: str,
    bind_mode: bool,
    emitted_so_far: set[str],
    type_table_rows: Mapping[str, Sequence[tuple[str, str]]],
    imports: set[str],
    warnings: list[str],
    blocks: list[str],
    enum_info_by_type: Mapping[str, AssimilatedEnumInfo] = frozendict(),
) -> None:
    tbl = proj.projected[target]
    mapping = proj.mapping_by_target[target]
    cls_name = proj.cls_by_target[target]
    is_tt = mapping.as_type_table

    classified = classify_table_fks(
        tbl,
        target=target,
        cls_name=cls_name,
        schema=schema,
        bind_mode=bind_mode,
        emitted_so_far=emitted_so_far,
        cls_by_target=proj.cls_by_target,
        warnings=warnings,
    )
    header_line, pk_py_override = _build_class_header(
        tbl,
        cls_name=cls_name,
        src=proj.src_by_target[target],
        is_tt=is_tt,
        bind_mode=bind_mode,
        preserved_constraints=classified.preserved_constraints,
        type_table_rows=type_table_rows,
        imports=imports,
        warnings=warnings,
        blocks=blocks,
    )
    cls_lines = [header_line, *(f"    {cmt}" for cmt in classified.deferred_comments)]

    pk_cols_list = tbl.pk_columns()
    has_temporal_pk = any(tc.is_primary_key for tc in tbl.temporal_constraints)
    multi_pk = len(pk_cols_list) > 1 and not has_temporal_pk

    for col in tbl.columns:
        # TypeTable inherits `code: Col[str] = col(unique=True)` (`TEXT`).
        if is_tt and col.name == "code":
            continue
        if (enum_info := enum_info_by_type.get(normalize_pg_type(col.pg_type))) is not None:
            cls_lines.append(_render_enum_col_line(col, enum_info))
            continue
        py_ty = (
            pk_py_override
            if is_tt and col.primary_key and pk_py_override is not None
            else map_pg_type(
                col.pg_type, imports, warnings, f"{cls_name}.{col.name}", bind_mode=bind_mode
            )
        )
        ann_ty = f"{py_ty} | None" if col.nullable else py_ty
        rhs = _render_column_rhs(
            tbl,
            col,
            mapping=mapping,
            multi_pk=multi_pk,
            has_temporal_pk=has_temporal_pk,
            inline_fk=classified.inline_by_col.get(col.name),
            cls_by_target=proj.cls_by_target,
            bind_mode=bind_mode,
            imports=imports,
        )
        cls_lines.append(f"    {col.name}: pg.Col[{ann_ty}] = {rhs}")

    constraints = render_table_constraints(
        tbl,
        target=target,
        is_tt=is_tt,
        multi_pk=multi_pk,
        pk_cols_list=pk_cols_list,
        demoted_pk=proj.demoted_pks.get(target),
        classified=classified,
        cls_by_target=proj.cls_by_target,
        bind_mode=bind_mode,
    )
    if constraints:
        cls_lines.append("    __constraints__ = (")
        cls_lines.extend(f"        {c_expr}," for c_expr in constraints)
        cls_lines.append("    )")
    blocks.append("\n".join(cls_lines))


def _assemble_scaffold_code(
    imports: set[str],
    blocks: Sequence[str],
    eff_adoption: AdoptionMap,
    proj: ScaffoldProjection,
    *,
    emit_app: bool,
    enum_cls_names: tuple[str, ...] = (),
) -> str:
    header_lines: list[str] = []
    if imports:
        header_lines.extend(sorted(imports))
        header_lines.append("")
    header_lines.append("import pgdorm as pg")
    if emit_app:
        header_lines.append("import pgdorm.migrate as pgm")

    sections = ["\n".join(header_lines), *blocks]
    if emit_app:
        sections.append(render_adoption_map(eff_adoption))
        all_cls = [*enum_cls_names, *(proj.cls_by_target[t] for t in proj.ordered_targets)]
        tbl_tuple = format_tuple_literal(all_cls)
        app_parts = [f"tables={tbl_tuple}"]
        if eff_adoption.ignore_tables:
            ign = ", ".join(repr(t) for t in sorted(eff_adoption.ignore_tables))
            app_parts.append(f"ignore_tables=frozenset({{{ign}}})")
        sections.append(f"APP = pgm.MigrationApp({', '.join(app_parts)})")
    return "\n\n\n".join(sections) + "\n"


def scaffold_models(
    snapshot: SchemaSnapshot,
    *,
    adoption: AdoptionMap | None = None,
    type_table_rows: Mapping[str, Sequence[tuple[str, str]]] = {},
    enum_types: Mapping[str, Sequence[str]] = frozendict(),
    mode: ScaffoldMode = "assimilate",
    emit_app: bool = True,
) -> ScaffoldResult:
    """Generate Python 3.15+ `pg.Table` / `pg.TypeTable` code from a schema snapshot."""
    bind_mode = mode == "bind"
    eff_adoption = (
        adoption
        if adoption is not None
        else suggest_adoption_map(
            snapshot,
            mode=mode,
            enum_types=frozendict() if bind_mode else enum_types,
        )
    )
    if bind_mode:
        validate_bind_table_names(snapshot, eff_adoption.ignore_tables)
    proj = build_scaffold_projection(snapshot, eff_adoption, bind_mode=bind_mode)

    emitted_so_far: set[str] = set()
    imports: set[str] = set()
    warnings: list[str] = []
    blocks: list[str] = []

    raw_enums = eff_adoption.enum_types or enum_types
    ref_enums = (
        frozendict()
        if bind_mode
        else collect_referenced_enums(snapshot, eff_adoption.ignore_tables, raw_enums)
    )
    enum_info_by_type, enum_cls_names = render_assimilated_enums(
        ref_enums, set(proj.ordered_targets), imports, warnings, blocks
    )

    for target in proj.ordered_targets:
        _render_table_block(
            target,
            proj,
            schema=snapshot.schema,
            bind_mode=bind_mode,
            emitted_so_far=emitted_so_far,
            type_table_rows=type_table_rows,
            imports=imports,
            warnings=warnings,
            blocks=blocks,
            enum_info_by_type=enum_info_by_type,
        )
        emitted_so_far.add(target)

    code = _assemble_scaffold_code(
        imports, blocks, eff_adoption, proj, emit_app=emit_app, enum_cls_names=enum_cls_names
    )
    enum_table_names = tuple(info.table_name for info in enum_info_by_type.values())
    return ScaffoldResult(
        code=code,
        adoption_map=eff_adoption,
        table_names=(*enum_table_names, *proj.ordered_targets),
        warnings=tuple(warnings),
    )
