from collections.abc import Mapping, Sequence

from pgdorm.migrate._assimilate._adoption import TableMapping
from pgdorm.migrate._assimilate._codegen_constraints import (
    ON_DELETE_MAP,
    ClassifiedFks,
    InlineColumnHints,
)
from pgdorm.migrate._assimilate._codegen_enums import AssimilatedEnumInfo
from pgdorm.migrate._assimilate._codegen_project import ScaffoldProjection
from pgdorm.migrate._assimilate._codegen_types import (
    SERVER_MANAGED_DEFAULT,
    map_col_type_and_mods,
    render_default_arg,
)
from pgdorm.migrate._catalog import ColumnSnapshot, FkSnapshot, TableSnapshot, normalize_pg_type


def _inline_fk_head(
    tbl: TableSnapshot,
    fk: FkSnapshot,
    cls_by_target: Mapping[str, str],
    *,
    target: str,
    projected: Mapping[str, TableSnapshot],
) -> tuple[str, list[str]]:
    if fk.ref_table == target:
        args = [] if fk.ref_columns == tbl.pk_columns() else [repr(fk.ref_columns[0])]
        return "pg.self_fk", args
    ref_tbl = projected.get(fk.ref_table)
    ref_cls = cls_by_target[fk.ref_table]
    ref_expr = (
        ref_cls
        if ref_tbl is not None and ref_tbl.pk_columns() == fk.ref_columns
        else f"{ref_cls}.{fk.ref_columns[0]}"
    )
    return "pg.fk", [ref_expr]


def render_inline_fk_rhs(
    tbl: TableSnapshot,
    col: ColumnSnapshot,
    fk: FkSnapshot,
    cls_by_target: Mapping[str, str],
    *,
    target: str,
    projected: Mapping[str, TableSnapshot],
    unique: bool,
) -> str:
    fn, fk_args = _inline_fk_head(tbl, fk, cls_by_target, target=target, projected=projected)
    on_del = ON_DELETE_MAP.get(fk.on_delete or "")
    if on_del and on_del != "no_action":
        fk_args.append(f"on_delete=pg.enums.OnDelete.{on_del.upper()}")
    if unique:
        fk_args.append("unique=True")
    if fk.deferrable:
        fk_args.append("deferrable=True")
        if fk.initially_deferred:
            fk_args.append("initially_deferred=True")
    if col.nullable:
        fk_args.append("default=None")
    return f"{fn}({', '.join(fk_args)})"


def _render_column_rhs(
    tbl: TableSnapshot,
    col: ColumnSnapshot,
    *,
    target: str,
    mapping: TableMapping,
    is_single_pk: bool,
    inline_fk: FkSnapshot | None,
    type_mods: Sequence[str],
    unique: bool,
    index: bool,
    proj: ScaffoldProjection,
    imports: set[str],
) -> str | None:
    if col.generated_expr is not None:
        gen_mode = "STORED" if col.generated_stored else "VIRTUAL"
        return f"pg.generated(mode=pg.enums.GeneratedMode.{gen_mode})"
    if is_single_pk:
        def_arg = render_default_arg(
            col,
            migrate_serial_to_identity=mapping.migrate_serial_to_identity,
            migrate_uuid_to_uuidv7=mapping.migrate_uuid_to_uuidv7,
            is_type_table=mapping.as_type_table,
            imports=imports,
        )
        if def_arg == SERVER_MANAGED_DEFAULT:
            return "pg.pk(server_managed=True)"
        return f"pg.pk(default={def_arg})" if def_arg else "pg.pk()"
    if inline_fk is not None:
        return render_inline_fk_rhs(
            tbl,
            col,
            inline_fk,
            proj.cls_by_target,
            target=target,
            projected=proj.projected,
            unique=unique,
        )
    col_args: list[str] = [*type_mods]
    if unique:
        col_args.append("unique=True")
    if index:
        col_args.append("index=True")
    def_arg = render_default_arg(
        col,
        migrate_serial_to_identity=mapping.migrate_serial_to_identity,
        imports=imports,
    )
    if def_arg == SERVER_MANAGED_DEFAULT:
        col_args.append("server_managed=True")
    elif def_arg:
        col_args.append(f"default={def_arg}")
    elif col.nullable:
        col_args.append("default=None")
    return f"pg.col({', '.join(col_args)})" if col_args else None


def _render_enum_col_line(
    col: ColumnSnapshot, enum_info: AssimilatedEnumInfo, *, unique: bool
) -> str:
    ann_ty = f"{enum_info.enum_cls_name} | None" if col.nullable else enum_info.enum_cls_name
    fk_args = [enum_info.cls_name]
    if unique:
        fk_args.append("unique=True")
    if col.nullable:
        fk_args.append("default=None")
    if len(fk_args) == 1:
        return f"    {enum_info.pk_col_name}: pg.Col[{ann_ty}]"
    return f"    {enum_info.pk_col_name}: pg.Col[{ann_ty}] = pg.fk({', '.join(fk_args)})"


def _render_regular_col_line(
    tbl: TableSnapshot,
    col: ColumnSnapshot,
    *,
    target: str,
    cls_name: str,
    mapping: TableMapping,
    pk_py_override: str | None,
    multi_pk: bool,
    has_temporal_pk: bool,
    classified: ClassifiedFks,
    hints: InlineColumnHints,
    proj: ScaffoldProjection,
    imports: set[str],
    warnings: list[str],
    tt_enum_by_target: Mapping[str, str],
) -> str:
    inline_fk = classified.inline_by_col.get(col.name)
    is_single_pk = col.primary_key and not multi_pk and not has_temporal_pk
    type_mods: tuple[str, ...]
    tt_enum = tt_enum_by_target.get(inline_fk.ref_table) if inline_fk is not None else None
    if mapping.as_type_table and col.primary_key and pk_py_override is not None:
        py_ty, type_mods = pk_py_override, ()
    elif tt_enum is not None:
        py_ty, type_mods = tt_enum, ()
    else:
        py_ty, type_mods = map_col_type_and_mods(
            col.pg_type,
            imports,
            warnings,
            f"{cls_name}.{col.name}",
            allow_inline_mods=(
                col.generated_expr is None and not is_single_pk and inline_fk is None
            ),
        )
    ann_ty = f"{py_ty} | None" if col.nullable else py_ty
    rhs = _render_column_rhs(
        tbl,
        col,
        target=target,
        mapping=mapping,
        is_single_pk=is_single_pk,
        inline_fk=inline_fk,
        type_mods=type_mods,
        unique=col.name in hints.unique_cols,
        index=col.name in hints.index_cols,
        proj=proj,
        imports=imports,
    )
    if (
        tt_enum is not None
        and inline_fk is not None
        and rhs == f"pg.fk({proj.cls_by_target[inline_fk.ref_table]})"
    ):
        rhs = None
    return (
        f"    {col.name}: pg.Col[{ann_ty}]"
        if rhs is None
        else f"    {col.name}: pg.Col[{ann_ty}] = {rhs}"
    )


def render_table_columns(
    tbl: TableSnapshot,
    *,
    target: str,
    cls_name: str,
    mapping: TableMapping,
    pk_py_override: str | None,
    multi_pk: bool,
    has_temporal_pk: bool,
    classified: ClassifiedFks,
    hints: InlineColumnHints,
    proj: ScaffoldProjection,
    imports: set[str],
    warnings: list[str],
    enum_info_by_type: Mapping[str, AssimilatedEnumInfo],
    tt_enum_by_target: Mapping[str, str] = frozendict(),
) -> list[str]:
    is_tt = mapping.as_type_table
    lines: list[str] = []
    for col in tbl.columns:
        # TypeTable inherits `code: Col[str] = col(unique=True)` (`TEXT`).
        if is_tt and col.name == "code":
            continue
        if (enum_info := enum_info_by_type.get(normalize_pg_type(col.pg_type))) is not None:
            lines.append(
                _render_enum_col_line(col, enum_info, unique=col.name in hints.unique_cols)
            )
            continue
        lines.append(
            _render_regular_col_line(
                tbl,
                col,
                target=target,
                cls_name=cls_name,
                mapping=mapping,
                pk_py_override=pk_py_override,
                multi_pk=multi_pk,
                has_temporal_pk=has_temporal_pk,
                classified=classified,
                hints=hints,
                proj=proj,
                imports=imports,
                warnings=warnings,
                tt_enum_by_target=tt_enum_by_target,
            )
        )
    return lines
