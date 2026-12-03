from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.enums import _require_enum
from pgdorm.migrate._assimilate._adoption import (
    AdoptionMap,
    suggest_adoption_map,
)
from pgdorm.migrate._assimilate._codegen_columns import render_table_columns
from pgdorm.migrate._assimilate._codegen_constraints import (
    classify_table_fks,
    collect_inline_column_hints,
    format_tuple_literal,
    render_table_constraints,
)
from pgdorm.migrate._assimilate._codegen_enums import (
    AssimilatedEnumInfo,
    collect_referenced_enums,
    render_assimilated_enums,
    validate_bind_table_names,
)
from pgdorm.migrate._assimilate._codegen_expr import render_table_generated
from pgdorm.migrate._assimilate._codegen_project import (
    ScaffoldProjection,
    build_scaffold_projection,
    snake_to_pascal,
)
from pgdorm.migrate._assimilate._codegen_types import (
    needs_strict_pk_off,
    render_adoption_map,
    render_type_table_enum,
)
from pgdorm.migrate._catalog import (
    SchemaSnapshot,
    TableSnapshot,
    normalize_pg_type,
)
from pgdorm.migrate.enums import ScaffoldMode

__all__ = ["ScaffoldResult", "scaffold_models", "snake_to_pascal"]


@dataclass(frozen=True, kw_only=True, slots=True)
class ScaffoldResult:
    """Generated compliant `pgdorm` models and paired `AdoptionMap`."""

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

    return f"class {cls_name}({', '.join([base_cls, *header_kwargs])}):", pk_py_override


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
    legacy_flag: list[bool],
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
    enum_cols = frozenset(
        c.name for c in tbl.columns if normalize_pg_type(c.pg_type) in enum_info_by_type
    )
    hints = collect_inline_column_hints(
        tbl,
        is_tt=is_tt,
        multi_pk=multi_pk,
        has_temporal_pk=has_temporal_pk,
        demoted_pk=proj.demoted_pks.get(target),
        classified=classified,
        enum_cols=enum_cols,
    )
    cls_lines.extend(
        render_table_columns(
            tbl,
            target=target,
            cls_name=cls_name,
            mapping=mapping,
            pk_py_override=pk_py_override,
            multi_pk=multi_pk,
            has_temporal_pk=has_temporal_pk,
            classified=classified,
            hints=hints,
            proj=proj,
            bind_mode=bind_mode,
            imports=imports,
            warnings=warnings,
            enum_info_by_type=enum_info_by_type,
        )
    )
    gen_items = render_table_generated(tbl, legacy_flag)
    if gen_items:
        cls_lines.extend(
            [
                "",
                "    @classmethod",
                "    def __generated__(cls) -> tuple[pg.Generated, ...]:",
                "        return (",
                *(f"            {g_expr}," for g_expr in gen_items),
                "        )",
            ]
        )
    constraints = render_table_constraints(
        tbl,
        target=target,
        is_tt=is_tt,
        multi_pk=multi_pk,
        pk_cols_list=pk_cols_list,
        demoted_pk=proj.demoted_pks.get(target),
        classified=classified,
        hints=hints,
        cls_by_target=proj.cls_by_target,
        bind_mode=bind_mode,
        imports=imports,
        legacy_flag=legacy_flag,
    )
    if constraints:
        cls_lines.extend(
            [
                "",
                "    @classmethod",
                "    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:",
                "        return (",
                *(f"            {c_expr}," for c_expr in constraints),
                "        )",
            ]
        )
    blocks.append("\n".join(cls_lines))


def _assemble_scaffold_code(
    imports: set[str],
    blocks: Sequence[str],
    eff_adoption: AdoptionMap,
    proj: ScaffoldProjection,
    *,
    emit_app: bool,
    needs_pgm: bool = False,
    enum_cls_names: tuple[str, ...] = (),
) -> str:
    header_lines: list[str] = []
    if imports:
        header_lines.extend(sorted(imports))
        header_lines.append("")
    header_lines.append("import pgdorm as pg")
    if emit_app or needs_pgm:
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
    mode: ScaffoldMode = ScaffoldMode.ASSIMILATE,
    emit_app: bool = True,
) -> ScaffoldResult:
    """Generate `pg.Table` / `pg.TypeTable` code from a schema snapshot."""
    _require_enum(mode, ScaffoldMode, param="mode")
    bind_mode = mode is ScaffoldMode.BIND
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
    legacy_flag: list[bool] = []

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
            legacy_flag=legacy_flag,
            enum_info_by_type=enum_info_by_type,
        )
        emitted_so_far.add(target)

    code = _assemble_scaffold_code(
        imports,
        blocks,
        eff_adoption,
        proj,
        emit_app=emit_app,
        needs_pgm=bool(legacy_flag),
        enum_cls_names=enum_cls_names,
    )
    enum_table_names = tuple(info.table_name for info in enum_info_by_type.values())
    return ScaffoldResult(
        code=code,
        adoption_map=eff_adoption,
        table_names=(*enum_table_names, *proj.ordered_targets),
        warnings=tuple(warnings),
    )
