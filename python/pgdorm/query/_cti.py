from collections.abc import Mapping

from pgdorm._pgdorm import RustCompiledQuery, RustPgType
from pgdorm.model import CtiSubtypeInfo, ExprBase, PgValue, Table, UnsetType
from pgdorm.query._compile_specs import (
    CtiColBindSpec,
    CtiInsertCompileSpec,
    CtiStepCompileSpec,
    InsertSubtypeCompileSpec,
    InsertValueSpec,
)
from pgdorm.query._dml import Insert, InsertSubtype
from pgdorm.query._select_cols import CurrvalRef, ReturningRefBase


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


def _collect_root_insert_cols(
    root: type[Table], inst: Table, search_path: str | None
) -> tuple[list[str], list[InsertValueSpec]]:
    cols: list[str] = []
    vals: list[InsertValueSpec] = []
    for name in root.__pg_own_columns__:
        c = root.__pg_columns__[name]
        if c.generated is not None:
            continue
        val: PgValue | ExprBase | CurrvalRef = getattr(inst, c.slot_name)
        if isinstance(val, CurrvalRef):
            ref_schema = val.table.__pg_schema__ or search_path
            cols.append(c.name)
            vals.append(
                InsertValueSpec(
                    kind="currval",
                    currval_schema=ref_schema,
                    currval_table=val.table.__pg_table__,
                    currval_column=val.column,
                )
            )
            continue
        if isinstance(val, ExprBase):
            cols.append(c.name)
            vals.append(InsertValueSpec(kind="expr", expr=val._rust))
            continue
        if val is None and (c.identity or c.default_sql is not None or c.server_managed):
            continue
        cols.append(c.name)
        vals.append(InsertValueSpec(kind="param", value=c._bind_value(val), pg_type=c.rust_pg_type))
    return cols, vals


def _build_subtype_step(
    step: type[Table],
    info: CtiSubtypeInfo[type[Table]],
    inst: Table,
    search_path: str | None,
) -> CtiStepCompileSpec:
    pk_name = info.pk_name
    disc_name = info.disjoint.discriminator_col if info.disjoint is not None else None
    extra_cols: list[CtiColBindSpec] = []
    for name in step.__pg_own_columns__:
        if name in (pk_name, disc_name):
            continue
        c = step.__pg_columns__[name]
        if c.generated is not None:
            continue
        sub_val: PgValue = getattr(inst, c.slot_name)
        if sub_val is None and (c.identity or c.default_sql is not None or c.server_managed):
            continue
        extra_cols.append(
            CtiColBindSpec(name=c.name, value=c._bind_value(sub_val), pg_type=c.rust_pg_type)
        )
    return CtiStepCompileSpec(
        schema=step.__pg_schema__ or search_path,
        table=step.__pg_table__,
        pk_name=pk_name,
        disc_name=disc_name,
        extra_cols=extra_cols,
        returning_cols=list(step.__pg_own_columns__),
    )


def compile_cti_insert[T: Table](
    stmt: Insert[T],
    *,
    search_path: str | None = None,
) -> RustCompiledQuery:
    """Compile a 1-RTT atomic multi-table CTI INSERT via typed Rust writable-CTE AST (M1)."""
    cls = stmt._table
    inst = stmt._instance
    if inst is None:
        raise ValueError("Insert statement has no .values(...) attached")
    if stmt._on_conflict is not None:
        raise ValueError("ON CONFLICT is not supported on multi-table CTI inserts")

    root, subtypes = cti_chain(cls)
    owner_to_alias: dict[str, str] = {root.__pg_table__: "_pgdorm_cti_0"}
    root_cols, root_vals = _collect_root_insert_cols(root, inst, search_path)

    steps: list[CtiStepCompileSpec] = []
    for idx, (step, info) in enumerate(subtypes, start=1):
        owner_to_alias[step.__pg_table__] = f"_pgdorm_cti_{idx}"
        steps.append(_build_subtype_step(step, info, inst, search_path))

    returning = _returning_pairs(cls, stmt._returning, owner_to_alias) if stmt._returning else []
    return RustCompiledQuery.compile_cti_insert(
        CtiInsertCompileSpec(
            root_schema=root.__pg_schema__ or search_path,
            root_table=root.__pg_table__,
            root_cols=root_cols,
            root_values=root_vals,
            root_returning_cols=list(root.__pg_own_columns__),
            steps=steps,
            returning=returning,
            tag=stmt._tag,
        )
    )


def _collect_subtype_values(
    cls: type[Table], values_map: Mapping[str, PgValue | UnsetType]
) -> tuple[list[str], list[PgValue], list[RustPgType]]:
    ins_cols: list[str] = []
    vals: list[PgValue] = []
    types: list[RustPgType] = []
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
        elif c.identity or c.default_sql is not None or c.server_managed or c.nullable:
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
