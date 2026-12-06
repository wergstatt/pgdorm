from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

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
)
from pgdorm.migrate._assimilate._codegen_expr import render_table_generated
from pgdorm.migrate._assimilate._codegen_project import (
    ScaffoldProjection,
    build_scaffold_projection,
    rewrite_table_enum_cols,
    snake_to_pascal,
)
from pgdorm.migrate._assimilate._codegen_types import (
    render_adoption_map,
    render_type_table_block,
)
from pgdorm.migrate._catalog import (
    SchemaSnapshot,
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
    extensions: tuple[str, ...] = ()
    recovered_objects: tuple[Path, ...] = ()


def _build_class_header(
    cls_name: str,
    *,
    schema: str,
    preserved_constraints: tuple[str, ...],
) -> str:
    header_kwargs: list[str] = [f"schema={schema!r}"]
    if preserved_constraints:
        pc_lit = format_tuple_literal([repr(c) for c in sorted(preserved_constraints)])
        header_kwargs.append(f"preserved_constraints={pc_lit}")
    return f"class {cls_name}({', '.join(['pg.Table', *header_kwargs])}):"


def _render_table_block(
    target: str,
    proj: ScaffoldProjection,
    *,
    schema: str,
    emitted_so_far: set[str],
    type_table_rows: Mapping[str, Sequence[tuple[str, str]]],
    imports: set[str],
    warnings: list[str],
    blocks: list[str],
    legacy_flag: list[bool],
    enum_info_by_type: Mapping[str, AssimilatedEnumInfo] = frozendict(),
    tt_enum_by_target: dict[str, str],
) -> None:
    tbl = proj.projected[target]
    mapping = proj.mapping_by_target[target]
    cls_name = proj.cls_by_target[target]
    if mapping.as_type_table:
        tt_enum_by_target[target] = cls_name
        src_name = proj.src_by_target[target]
        blocks.append(
            render_type_table_block(
                cls_name, type_table_rows.get(src_name, ()), warnings, src_name, schema=schema
            )
        )
        return

    classified = classify_table_fks(
        tbl,
        target=target,
        cls_name=cls_name,
        schema=schema,
        emitted_so_far=emitted_so_far,
        cls_by_target=proj.cls_by_target,
        warnings=warnings,
    )
    header_line = _build_class_header(
        cls_name, schema=schema, preserved_constraints=classified.preserved_constraints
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
        is_tt=False,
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
            pk_py_override=None,
            multi_pk=multi_pk,
            has_temporal_pk=has_temporal_pk,
            classified=classified,
            hints=hints,
            proj=proj,
            imports=imports,
            warnings=warnings,
            enum_info_by_type=enum_info_by_type,
            tt_enum_by_target=tt_enum_by_target,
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
    enum_col_renames = {
        c.name: enum_info.pk_col_name
        for c in tbl.columns
        if (enum_info := enum_info_by_type.get(normalize_pg_type(c.pg_type))) is not None
        and c.name != enum_info.pk_col_name
    }
    constraints_tbl = rewrite_table_enum_cols(tbl, enum_col_renames)
    constraints_hints = (
        replace(
            hints,
            unique_cols=frozenset(enum_col_renames.get(c, c) for c in hints.unique_cols),
            index_cols=frozenset(enum_col_renames.get(c, c) for c in hints.index_cols),
        )
        if enum_col_renames
        else hints
    )
    constraints_pk = tuple(enum_col_renames.get(c, c) for c in pk_cols_list)
    constraints = render_table_constraints(
        constraints_tbl,
        target=target,
        is_tt=False,
        multi_pk=multi_pk,
        pk_cols_list=constraints_pk,
        demoted_pk=proj.demoted_pks.get(target),
        classified=classified,
        hints=constraints_hints,
        cls_by_target=proj.cls_by_target,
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
    schemas: tuple[str, ...],
    emit_app: bool,
    needs_pgm: bool = False,
    enum_cls_names: tuple[str, ...] = (),
    required_extensions: tuple[str, ...] = (),
) -> str:
    header_lines: list[str] = []
    has_pgm_import = "import pgdorm.migrate as pgm" in imports
    std_imports = sorted(i for i in imports if i != "import pgdorm.migrate as pgm")
    if std_imports:
        header_lines.extend(std_imports)
        header_lines.append("")
    header_lines.append("import pgdorm as pg")
    if emit_app or needs_pgm or has_pgm_import:
        header_lines.append("import pgdorm.migrate as pgm")

    sections = ["\n".join(header_lines), *blocks]
    if emit_app:
        sections.append(render_adoption_map(eff_adoption))
        all_cls = [*enum_cls_names, *(proj.cls_by_target[t] for t in proj.ordered_targets)]
        tbl_tuple = format_tuple_literal(all_cls)
        sch_tuple = format_tuple_literal([repr(s) for s in schemas])
        app_parts = [f"schemas={sch_tuple}", f"tables={tbl_tuple}"]
        if required_extensions:
            ext_tuple = format_tuple_literal([repr(e) for e in required_extensions])
            app_parts.append(f"extensions={ext_tuple}")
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
    required_extensions: Sequence[str] = (),
) -> ScaffoldResult:
    """Generate `pg.Table` / `pg.TypeTable` code from a schema snapshot."""
    _require_enum(mode, ScaffoldMode, param="mode")
    eff_adoption = (
        adoption
        if adoption is not None
        else suggest_adoption_map(snapshot, mode=mode, enum_types=enum_types)
    )
    proj = build_scaffold_projection(snapshot, eff_adoption)

    emitted_so_far: set[str] = set()
    imports: set[str] = set()
    warnings: list[str] = []
    blocks: list[str] = []
    legacy_flag: list[bool] = []

    raw_enums = eff_adoption.enum_types or enum_types
    ref_enums = collect_referenced_enums(snapshot, eff_adoption.ignore_tables, raw_enums)
    enum_info_by_type, enum_cls_names = render_assimilated_enums(
        ref_enums, set(proj.ordered_targets), imports, warnings, blocks
    )

    tt_enum_by_target: dict[str, str] = {}
    for target in proj.ordered_targets:
        _render_table_block(
            target,
            proj,
            schema=snapshot.schema,
            emitted_so_far=emitted_so_far,
            type_table_rows=type_table_rows,
            imports=imports,
            warnings=warnings,
            blocks=blocks,
            legacy_flag=legacy_flag,
            enum_info_by_type=enum_info_by_type,
            tt_enum_by_target=tt_enum_by_target,
        )
        emitted_so_far.add(target)

    norm_exts = tuple(sorted(set(required_extensions)))
    enum_schemas = {t.split(".", 1)[0] for t in ref_enums if "." in t} | (
        {"public"} if any("." not in t for t in ref_enums) else set()
    )
    app_schemas = (snapshot.schema, *sorted(enum_schemas - {snapshot.schema}))
    code = _assemble_scaffold_code(
        imports,
        blocks,
        eff_adoption,
        proj,
        schemas=app_schemas,
        emit_app=emit_app,
        needs_pgm=bool(legacy_flag),
        enum_cls_names=enum_cls_names,
        required_extensions=norm_exts,
    )
    enum_table_names = tuple(info.table_name for info in enum_info_by_type.values())
    return ScaffoldResult(
        code=code,
        adoption_map=eff_adoption,
        table_names=(*enum_table_names, *proj.ordered_targets),
        warnings=tuple(warnings),
        extensions=norm_exts,
    )
