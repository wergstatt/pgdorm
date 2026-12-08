from collections.abc import Mapping

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPgType
from pgdorm.model import (
    ColBase,
    CtiSubtypeInfo,
    ExprBase,
    OrderSpec,
    ParamRefBase,
    PgValue,
    Table,
    UnsetType,
)
from pgdorm.query._compile_specs import (
    EMPTY_WINDOW_SPEC,
    INNER_JOIN,
    CteCompileSpec,
    CtiColBindSpec,
    CtiInsertCompileSpec,
    CtiStepCompileSpec,
    InsertFromSelectCompileSpec,
    InsertSubtypeCompileSpec,
    InsertValueSpec,
    JoinCompileSpec,
    SelectCompileSpec,
    UnnestCompileSpec,
)
from pgdorm.query._dml import Insert, InsertMany, InsertSubtype
from pgdorm.query._select_cols import CurrvalRef, ReturningRef, ReturningRefBase


def cti_chain(
    cls: type[Table],
) -> tuple[type[Table], list[tuple[type[Table], CtiSubtypeInfo[type[Table]]]]]:
    """Return `(root_table, [(subtype, info), ...])` ordered root -> ... -> leaf."""
    subtypes: list[tuple[type[Table], CtiSubtypeInfo[type[Table]]]] = []
    cur: type[Table] = cls
    while isinstance(cur.__pg_inheritance__, CtiSubtypeInfo):
        info = cur.__pg_inheritance__
        subtypes.append((cur, info))
        cur = info.parent
    subtypes.reverse()
    return cur, subtypes


def _returning_pairs(
    cls: type[Table],
    stmt_returning: tuple[ReturningRefBase, ...],
    owner_to_alias: dict[str, str],
) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for ref in stmt_returning:
        if ref.kind != "col":
            raise ValueError(f"CTI insert does not support RETURNING {ref.kind.upper()}()")
        col = cls.__pg_columns__[ref.column]
        pairs.append((owner_to_alias[col.owner.__pg_table__], col.name))
    return pairs


def encode_insert_value(
    c: ColBase,
    val: PgValue | ExprBase | CurrvalRef | ParamRefBase,
    search_path: str | None,
) -> InsertValueSpec:
    match val:
        case CurrvalRef():
            return InsertValueSpec(
                kind="currval",
                currval_schema=val.table.__pg_schema__ or search_path,
                currval_table=val.table.__pg_table__,
                currval_column=val.column,
            )
        case ParamRefBase():
            return InsertValueSpec(kind="param_slot", slot_name=val.name, pg_type=c.rust_pg_type)
        case ExprBase():
            return InsertValueSpec(kind="expr", expr=val._rust)
        case _:
            return InsertValueSpec(kind="param", value=c._bind_value(val), pg_type=c.rust_pg_type)


def _is_server_default(c: ColBase) -> bool:
    return c.identity or c.default_sql is not None or c.server_managed


def _collect_root_insert_cols(
    root: type[Table], inst: Table, search_path: str | None
) -> tuple[list[str], list[InsertValueSpec]]:
    cols, vals = [], []
    for name in root.__pg_own_columns__:
        c = root.__pg_columns__[name]
        val: PgValue | ExprBase | CurrvalRef = getattr(inst, c.slot_name)
        if c.generated is None and not (val is None and _is_server_default(c)):
            cols.append(c.name)
            vals.append(encode_insert_value(c, val, search_path))
    return cols, vals


def _build_subtype_step(
    step: type[Table], info: CtiSubtypeInfo[type[Table]], inst: Table, search_path: str | None
) -> CtiStepCompileSpec:
    pk_name = info.pk_name
    disc_name = info.disjoint.discriminator_col if info.disjoint is not None else None
    extra_cols = [
        CtiColBindSpec(name=c.name, value=c._bind_value(sub_val), pg_type=c.rust_pg_type)
        for name in step.__pg_own_columns__
        if name not in (pk_name, disc_name)
        and (c := step.__pg_columns__[name]).generated is None
        and not ((sub_val := getattr(inst, c.slot_name)) is None and _is_server_default(c))
    ]
    return CtiStepCompileSpec(
        schema=step.__pg_schema__ or search_path,
        table=step.__pg_table__,
        pk_name=pk_name,
        disc_name=disc_name,
        extra_cols=extra_cols,
        returning_cols=list(step.__pg_own_columns__),
    )


def compile_cti_insert[T: Table](
    stmt: Insert[T], *, search_path: str | None = None
) -> RustCompiledQuery:
    cls, inst = stmt._table, stmt._instance
    if inst is None:
        raise ValueError("Insert statement has no .values(...) attached")
    if stmt._on_conflict is not None:
        raise ValueError("ON CONFLICT is not supported on multi-table CTI inserts")
    root, subtypes = cti_chain(cls)
    owner_to_alias = {
        root.__pg_table__: "_pgdorm_cti_0",
        **{step.__pg_table__: f"_pgdorm_cti_{i}" for i, (step, _) in enumerate(subtypes, 1)},
    }
    root_cols, root_vals = _collect_root_insert_cols(root, inst, search_path)
    return RustCompiledQuery.compile_cti_insert(
        CtiInsertCompileSpec(
            root_schema=root.__pg_schema__ or search_path,
            root_table=root.__pg_table__,
            root_cols=root_cols,
            root_values=root_vals,
            root_returning_cols=list(root.__pg_own_columns__),
            steps=[_build_subtype_step(s, i, inst, search_path) for s, i in subtypes],
            returning=_returning_pairs(cls, stmt._returning, owner_to_alias)
            if stmt._returning
            else [],
            tag=stmt._tag,
        )
    )


def _unnest_spec(
    cols: list[str], col_map: dict[str, tuple[RustPgType, list[PgValue]]]
) -> UnnestCompileSpec:
    return UnnestCompileSpec(
        alias="u",
        columns=cols,
        column_types=[col_map[c][0] for c in cols],
        column_arrays=[col_map[c][1] for c in cols],
    )


def _compile_cti_ifs(
    tbl: type[Table],
    cols: list[str],
    src_spec: SelectCompileSpec,
    *,
    return_own: bool,
    search_path: str | None,
) -> RustCompiledQuery:
    ret = [ReturningRef(kind="col", column=c) for c in tbl.__pg_own_columns__] if return_own else []
    return RustCompiledQuery.compile_insert_from_select(
        InsertFromSelectCompileSpec(
            schema=tbl.__pg_schema__ or search_path,
            table=tbl.__pg_table__,
            columns=cols,
            source=RustCompiledQuery.compile_select(src_spec),
            returning=ret,
        )
    )


def _cti_many_step(
    step: type[Table],
    info: CtiSubtypeInfo[type[Table]],
    prev: str,
    col_map: dict[str, tuple[RustPgType, list[PgValue]]],
    *,
    return_own: bool,
    search_path: str | None,
) -> tuple[CteCompileSpec, RustCompiledQuery]:
    prev_ord = f"{prev}_ord"
    disc = info.disjoint.discriminator_col if info.disjoint is not None else None
    prev_cols = [info.pk_name, *([disc] if disc is not None else [])]
    ord_exprs: list[tuple[RustExpr, str | None]] = [
        *((RustExpr.column(c, None), None) for c in prev_cols),
        (RustExpr.func("row_number", [], window=EMPTY_WINDOW_SPEC), "_ord"),
    ]
    ord_cte = CteCompileSpec(
        name=prev_ord,
        base=RustCompiledQuery.compile_select(
            SelectCompileSpec(table=prev, select_exprs=ord_exprs, is_cte_ref=True)
        ),
    )
    extra_cols = [c for c in step.__pg_own_columns__ if c not in prev_cols and c in col_map]
    joins: list[JoinCompileSpec] | None = None
    if extra_cols:  # pragma: no branch - all Dormitory CTI subtypes carry own columns
        joins = [
            JoinCompileSpec(
                kind=INNER_JOIN,
                alias="u",
                unnest=_unnest_spec(extra_cols, col_map),
                on_expr=RustExpr.binary(
                    RustExpr.column("_ord", prev_ord), "=", RustExpr.column("ord", "u")
                ),
            )
        ]
    src_spec = SelectCompileSpec(
        table=prev_ord,
        columns=[*((prev_ord, c) for c in prev_cols), *(("u", c) for c in extra_cols)],
        joins=joins,
        is_cte_ref=True,
    )
    return ord_cte, _compile_cti_ifs(
        step, [*prev_cols, *extra_cols], src_spec, return_own=return_own, search_path=search_path
    )


def compile_cti_insert_many[T: Table](
    stmt: InsertMany[T],
    im_cols: list[str],
    col_types: list[RustPgType],
    col_arrays: list[list[PgValue]],
    *,
    search_path: str | None = None,
) -> RustCompiledQuery:
    if stmt._on_conflict is not None:
        raise ValueError("ON CONFLICT is not supported on multi-table CTI inserts")
    cls = stmt._table
    col_map = dict(zip(im_cols, zip(col_types, col_arrays, strict=True), strict=True))
    root, subtypes = cti_chain(cls)
    owner_to_alias = {
        root.__pg_table__: "_pgdorm_cti_0",
        **{step.__pg_table__: f"_pgdorm_cti_{i}" for i, (step, _) in enumerate(subtypes, 1)},
    }
    root_cols = [
        c
        for c in root.__pg_own_columns__
        if c in col_map
        and not (
            all(v is None for v in col_map[c][1]) and _is_server_default(root.__pg_columns__[c])
        )
    ]
    root_src = SelectCompileSpec(
        table="",
        columns=[("u", c) for c in root_cols],
        unnest_from=_unnest_spec(root_cols, col_map),
        order_by=[OrderSpec(table="u", column="ord")],
    )
    cte_specs = [
        CteCompileSpec(
            name="_pgdorm_cti_0",
            base=_compile_cti_ifs(
                root, root_cols, root_src, return_own=True, search_path=search_path
            ),
        )
    ]
    main_q: RustCompiledQuery | None = None
    for idx, (step, info) in enumerate(subtypes, start=1):
        is_main = not stmt._returning and idx == len(subtypes)
        ord_cte, step_ins = _cti_many_step(
            step,
            info,
            f"_pgdorm_cti_{idx - 1}",
            col_map,
            return_own=not is_main,
            search_path=search_path,
        )
        cte_specs.append(ord_cte)
        if is_main:
            main_q = step_ins
        else:
            cte_specs.append(CteCompileSpec(name=f"_pgdorm_cti_{idx}", base=step_ins))
    if main_q is None:
        main_q = RustCompiledQuery.compile_select(
            SelectCompileSpec(
                table="_pgdorm_cti_0",
                columns=_returning_pairs(cls, stmt._returning, owner_to_alias),
                joins=[
                    JoinCompileSpec(
                        kind=INNER_JOIN, table=f"_pgdorm_cti_{i}", using_cols=[info.pk_name]
                    )
                    for i, (_, info) in enumerate(subtypes, start=1)
                ],
                is_cte_ref=True,
            )
        )
    return RustCompiledQuery.compile_with_ctes(cte_specs, main_q, tag=stmt._tag)


def _collect_subtype_values(
    cls: type[Table], values_map: Mapping[str, PgValue | UnsetType]
) -> tuple[list[str], list[PgValue], list[RustPgType]]:
    ins_cols, vals, types = [], [], []
    for name in cls.__pg_own_columns__:
        c = cls.__pg_columns__[name]
        if c.generated is not None:
            continue
        raw_val = values_map.get(name)
        if name in values_map and not isinstance(raw_val, UnsetType):
            val: PgValue = raw_val
        elif c.default_factory is not None:
            val = c.default_factory()
        elif not isinstance(c.default, UnsetType):
            val = c.default
        elif _is_server_default(c) or c.nullable:
            continue
        else:
            raise TypeError(f"insert_subtype({cls.__name__}) missing required column: {name!r}")
        ins_cols.append(c.name)
        vals.append(c._bind_value(val))
        types.append(c.rust_pg_type)
    return ins_cols, vals, types


def _collect_subtype_returning[T: Table](
    stmt: InsertSubtype[T], search_path: str | None
) -> tuple[list[tuple[str | None, str]], list[tuple[str, str]]]:
    if not stmt._returning:
        return [], []
    if not stmt._hydrate_table:
        return [], [("", r.column) for r in stmt._returning]
    cls = stmt._table
    root, subtypes = cti_chain(cls)
    anc_list = [root, *(step for step, _ in subtypes[:-1])]
    owner_to_alias: dict[str, str] = {cls.__pg_table__: "_pgdorm_sub"}
    ancestors: list[tuple[str | None, str]] = []
    for anc in reversed(anc_list):
        owner_to_alias[anc.__pg_table__] = anc.__pg_table__
        ancestors.append((anc.__pg_schema__ or search_path, anc.__pg_table__))
    return ancestors, _returning_pairs(cls, stmt._returning, owner_to_alias)


def compile_insert_subtype[T: Table](
    stmt: InsertSubtype[T],
    *,
    search_path: str | None = None,
) -> RustCompiledQuery:
    """Attach/promote an existing parent row into a CTI subtype table in 1 RTT (M1)."""
    cls = stmt._table
    info = cls.__pg_inheritance__
    if not isinstance(info, CtiSubtypeInfo):  # pragma: no cover - guarded by pg.insert_subtype()
        raise ValueError(f"{cls.__name__} is not a joined=True CTI subtype")  # noqa: TRY004

    values_map = dict(stmt._values)
    if info.disjoint is not None and info.disjoint.discriminator_col not in values_map:
        values_map[info.disjoint.discriminator_col] = info.disjoint.variant

    ins_cols, vals, types = _collect_subtype_values(cls, values_map)
    ancestors, returning = _collect_subtype_returning(stmt, search_path)
    return RustCompiledQuery.compile_insert_subtype(
        InsertSubtypeCompileSpec(
            schema=cls.__pg_schema__ or search_path,
            table=cls.__pg_table__,
            pk_name=info.pk_name,
            columns=ins_cols,
            values=vals,
            value_types=types,
            sub_returning_cols=list(cls.__pg_own_columns__),
            ancestors=ancestors,
            hydrate_table=stmt._hydrate_table,
            returning=returning,
            tag=stmt._tag,
        )
    )
