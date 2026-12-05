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
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    FkSnapshot,
    TableSnapshot,
    normalize_pg_type,
    normalize_sql_expr,
)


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


def _unique_nulls_kwarg(col: ColumnSnapshot, *, nulls_not_distinct: bool) -> str | None:
    if not col.nullable:
        return None
    mode = "NOT_DISTINCT" if nulls_not_distinct else "DISTINCT"
    return f"nulls=pg.enums.UniqueNulls.{mode}"


def render_inline_fk_rhs(
    tbl: TableSnapshot,
    col: ColumnSnapshot,
    fk: FkSnapshot,
    cls_by_target: Mapping[str, str],
    *,
    target: str,
    projected: Mapping[str, TableSnapshot],
    unique: bool,
    nulls_not_distinct: bool = False,
) -> str:
    fn, fk_args = _inline_fk_head(tbl, fk, cls_by_target, target=target, projected=projected)
    on_del = ON_DELETE_MAP.get(fk.on_delete or "") or "no_action"
    fk_args.append(f"on_delete=pg.enums.OnDelete.{on_del.upper()}")
    if unique:
        fk_args.append("unique=True")
        if n_arg := _unique_nulls_kwarg(col, nulls_not_distinct=nulls_not_distinct):
            fk_args.append(n_arg)
    if fk.deferrable:
        fk_args.append("deferrable=True")
        if fk.initially_deferred:
            fk_args.append("initially_deferred=True")
    if col.nullable:
        fk_args.append("default=None")
    return f"{fn}({', '.join(fk_args)})"


_STAMP_COLUMNS = frozendict({"created_at": "pg.created_at()", "updated_at": "pg.updated_at()"})


def _stamp_specifier(col: ColumnSnapshot, *, unique: bool, index: bool) -> str | None:
    # Conventional `timestamptz NOT NULL DEFAULT now()` audit columns adopt pgdorm's stamps.
    if unique or index or col.nullable or col.name not in _STAMP_COLUMNS:
        return None
    if normalize_pg_type(col.pg_type) != "timestamp with time zone":
        return None
    return _STAMP_COLUMNS[col.name] if normalize_sql_expr(col.default_sql) == "now()" else None


def _render_plain_col_rhs(
    col: ColumnSnapshot,
    *,
    mapping: TableMapping,
    type_mods: Sequence[str],
    unique: bool,
    nulls_not_distinct: bool,
    index: bool,
    imports: set[str],
) -> str | None:
    if stamp := _stamp_specifier(col, unique=unique, index=index):
        return stamp
    col_args: list[str] = [*type_mods]
    if unique:
        col_args.append("unique=True")
        if n_arg := _unique_nulls_kwarg(col, nulls_not_distinct=nulls_not_distinct):
            col_args.append(n_arg)
    if index:
        col_args.append("index=True")
    def_arg = render_default_arg(
        col, migrate_serial_to_identity=mapping.migrate_serial_to_identity, imports=imports
    )
    if def_arg == SERVER_MANAGED_DEFAULT:
        col_args.append("server_managed=True")
    elif def_arg:
        col_args.append(f"default={def_arg}")
    elif col.nullable:
        col_args.append("default=None")
    return f"pg.col({', '.join(col_args)})" if col_args else None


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
    nulls_not_distinct: bool,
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
            nulls_not_distinct=nulls_not_distinct,
        )
    return _render_plain_col_rhs(
        col,
        mapping=mapping,
        type_mods=type_mods,
        unique=unique,
        nulls_not_distinct=nulls_not_distinct,
        index=index,
        imports=imports,
    )


def _render_enum_col_line(
    col: ColumnSnapshot, enum_info: AssimilatedEnumInfo, *, unique: bool
) -> str:
    ann_ty = f"{enum_info.enum_cls_name} | None" if col.nullable else enum_info.enum_cls_name
    if not unique and not col.nullable:
        return f"    {enum_info.pk_col_name}: pg.Col[{ann_ty}]"
    fk_args = [enum_info.cls_name, "on_delete=pg.enums.OnDelete.RESTRICT"]
    if unique:
        fk_args.append("unique=True")
    if col.nullable:
        fk_args.append("default=None")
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
    if tt_enum is not None:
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
        nulls_not_distinct=col.name in hints.unique_nnd_cols,
        index=col.name in hints.index_cols,
        proj=proj,
        imports=imports,
    )
    if (
        tt_enum is not None
        and inline_fk is not None
        and rhs
        == f"pg.fk({proj.cls_by_target[inline_fk.ref_table]}, on_delete=pg.enums.OnDelete.RESTRICT)"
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
    lines: list[str] = []
    for col in tbl.columns:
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
