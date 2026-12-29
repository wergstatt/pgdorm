"""Projection column & PostgreSQL type inference helpers for CTEs, SetOps, and `.into(...)`."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, assert_never, runtime_checkable

from pgdorm.enums import GroupByKind
from pgdorm.model import (
    AliasedExpr,
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    ColBase,
    CollateNode,
    ColNode,
    CompareNode,
    CurrvalNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    ExtractNode,
    FilterNode,
    FuncNode,
    InAnyNode,
    InSubqueryNode,
    IsBoolNode,
    IsDistinctNode,
    IsNullNode,
    LikeNode,
    LitNode,
    NamedExpr,
    ParamRef,
    QueryBuildError,
    SubqueryNode,
    SubscriptNode,
    UnaryOpNode,
    WindowNode,
    lookup_builtin_func,
)
from pgdorm.query._ast._joins import (
    AsofJoinSpec,
    JoinSpec,
    KnnJoinSpec,
    LateralJoinSpec,
)
from pgdorm.query._ast._select_helpers import outer_join_nullified_aliases
from pgdorm.query._ast._sources import (
    Cte,
    CteRef,
    FuncSource,
    RecursiveCte,
    SelectLike,
    SelectSource,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    GroupByItem,
    MergeActionRef,
    NewRef,
    OldRef,
    split_union_members,
)


def item_source_col(item: object) -> ColBase | None:
    """Return the backing `ColBase` for a projection item (column, ref, or CTE/aliased expr)."""
    if isinstance(item, ColBase):
        return item
    if isinstance(item, (OldRef, NewRef)):
        return item.col
    if isinstance(item, ExprBase):
        cur: ExprBase | None = item._source_col
        while cur is not None:
            if isinstance(cur, ColBase):
                return cur
            cur = cur._source_col
    return None


def explicit_col_map(items: Sequence[object]) -> dict[str, ColBase | None]:
    """Map explicit projection column/alias names to their backing `ColBase` (if any)."""
    out: dict[str, ColBase | None] = {}
    for item in items:
        if isinstance(item, (ColBase, NamedExpr)):
            out[item.name] = item_source_col(item)
    return out


def clean_explicit_cte_names(explicit_names: Sequence[str]) -> list[str]:
    """Validate and deduplicate explicit CTE `columns=(...)` names."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for cname in explicit_names:
        if not isinstance(cname, str) or not cname.strip():
            raise QueryBuildError(f"CTE columns= has empty/whitespace column name {cname!r}")
        c = cname.strip()
        if c in seen:
            raise QueryBuildError(f"CTE columns= contains duplicate column name {c!r}")
        seen.add(c)
        cleaned.append(c)
    return cleaned


@runtime_checkable
class _HasPgTypeNode(Protocol):
    @property
    def pg_type(self) -> str | None: ...


type ProjectedEntry = tuple[str | None, str, ColBase | None]


def source_projected_entries(src: SelectSource) -> list[ProjectedEntry]:
    """Return `(col_name, pg_type, source_col)` entries for an implicit `FROM <src>` projection."""
    if is_concrete_table(src):
        meta = unwrap_table_cls(src).__pg_meta__
        entries: list[ProjectedEntry] = [
            (cname, col.pg_type, col) for cname, col in meta.columns.items()
        ]
        if meta.optimistic_lock and not any(c == "xmin" for c, _, _ in entries):
            entries.append(("xmin", "xid", None))
        return entries
    if isinstance(src, UnnestSource):
        u_entries: list[ProjectedEntry] = [(c, t, None) for c, t in src.col_types.items()]
        if src.with_ordinality:
            u_entries.append(("ord", "int8", None))
        return u_entries
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        return [(c, t, src._projected_col_defs.get(c)) for c, t in src._projected_cols.items()]
    if isinstance(src, FuncSource):
        f_entries: list[ProjectedEntry] = [
            (c, t, src._projected_col_defs.get(c)) for c, t in src.column_defs
        ]
        if src.with_ordinality:
            if not f_entries:
                f_entries.append((src.alias_name, "text", None))
            f_entries.append(("ord", "int8", None))
        return f_entries
    assert_never(src)


def returning_projected_entries(items: Sequence[object]) -> list[ProjectedEntry]:
    """Return `(col_name, pg_type, source_col)` entries for a DML `RETURNING ...` projection."""
    out: list[ProjectedEntry] = []
    for item in items:
        if is_concrete_table(item):
            meta = unwrap_table_cls(item).__pg_meta__
            out.extend((c, col.pg_type, col) for c, col in meta.columns.items())
            if meta.optimistic_lock and not any(c == "xmin" for c, _, _ in out):
                out.append(("xmin", "xid", None))
        else:
            out.append(item_projected_entry(item))
    return out


def _expr_pg_type_or_text(item: AliasedExpr[object] | ExprBase) -> str:
    node = item.node
    if (
        isinstance(node, _HasPgTypeNode)
        and isinstance(node.pg_type, str)
        and node.pg_type.startswith("custom:")
    ):
        return node.pg_type
    return item._pg_type or "text"


def item_projected_entry(item: object) -> ProjectedEntry:
    """Return `(output_name | None, pg_type, source_col)` for a single projection expression."""
    if isinstance(item, ColBase):
        return (item.name, item.pg_type, item)
    if isinstance(item, NamedExpr):
        pg_t = (
            _expr_pg_type_or_text(item)
            if isinstance(item, AliasedExpr)
            else (item._pg_type or "text")
        )
        return (item.name, pg_t, item_source_col(item))
    if isinstance(item, (OldRef, NewRef, MergeActionRef)):
        return (item.name, item._pg_type, None if isinstance(item, MergeActionRef) else item.col)
    if isinstance(item, ParamRef):
        return (None, item.pg_type, None)
    if isinstance(item, ExprBase):
        return (None, _expr_pg_type_or_text(item), None)
    return (None, "text", None)  # pragma: no cover  # defensive: unknown projection item fallback


_KNOWN_NULLABLE_SCALAR_BUILTINS: frozenset[str] = frozenset(
    {
        "array_dims",
        "array_length",
        "array_lower",
        "array_ndims",
        "array_position",
        "array_upper",
        "col_description",
        "current_setting",
        "nullif",
        "obj_description",
        "pg_get_serial_sequence",
        "regexp_match",
        "regexp_substr",
        "shobj_description",
        "to_regclass",
        "to_regcollation",
        "to_regdatabase",
        "to_regnamespace",
        "to_regoper",
        "to_regoperator",
        "to_regproc",
        "to_regprocedure",
        "to_regrole",
        "to_regtype",
        "to_regtypemod",
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _ProjNullEnv:
    col_nulls: Mapping[tuple[str | None, str], bool | None]
    nullified_aliases: frozenset[str]
    grouping_null_cols: frozenset[tuple[str | None, str]]
    default_alias: str | None = None


def _col_key_of_expr(expr: object) -> tuple[str | None, str] | None:
    node = expr.node if isinstance(expr, ExprBase) else expr
    return (node.table, node.name) if isinstance(node, ColNode) else None


def _grouping_nullified_cols(items: Sequence[object]) -> frozenset[tuple[str | None, str]]:
    nullified: set[tuple[str | None, str]] = set()
    for item in items:
        if not isinstance(item, GroupByItem):
            continue
        if item.kind in (GroupByKind.ROLLUP, GroupByKind.CUBE):
            nullified.update(ck for e in item.exprs if (ck := _col_key_of_expr(e)) is not None)
        else:
            key_sets = [
                {ck for e in gs if (ck := _col_key_of_expr(e)) is not None} for gs in item.sets
            ]
            nullified.update(set().union(*key_sets) - set.intersection(*key_sets))
    return frozenset(nullified)


def _put_col_null(
    alias: str,
    cname: str,
    val: bool | None,
    out: dict[tuple[str | None, str], bool | None],
    unqual_counts: dict[str, int],
) -> None:
    out[(alias, cname)] = val
    unqual_counts[cname] = unqual_counts.get(cname, 0) + 1
    out[(None, cname)] = val


def _record_table_nulls(
    src: object,
    nullified_aliases: frozenset[str],
    out: dict[tuple[str | None, str], bool | None],
    unqual_counts: dict[str, int],
) -> None:
    alias = source_alias_name(src)
    is_outer = alias in nullified_aliases
    meta = unwrap_table_cls(src).__pg_meta__
    for cname, col in meta.columns.items():
        _put_col_null(alias, cname, True if is_outer else col.nullable, out, unqual_counts)
    if meta.optimistic_lock:
        out[(alias, "xmin")] = is_outer


def _record_cte_nulls(
    src: Cte | WriteCte | RecursiveCte | CteRef,
    nullified_aliases: frozenset[str],
    out: dict[tuple[str | None, str], bool | None],
    unqual_counts: dict[str, int],
) -> None:
    is_outer = src.name in nullified_aliases
    for cname in src._projected_cols:
        sc = src._projected_col_defs.get(cname)
        base_null = src._projected_nulls.get(cname, sc.nullable if sc is not None else None)
        _put_col_null(src.name, cname, True if is_outer else base_null, out, unqual_counts)


def _record_source_nulls(
    src: object,
    nullified_aliases: frozenset[str],
    out: dict[tuple[str | None, str], bool | None],
    unqual_counts: dict[str, int],
) -> None:
    if is_concrete_table(src):
        _record_table_nulls(src, nullified_aliases, out, unqual_counts)
    elif isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        _record_cte_nulls(src, nullified_aliases, out, unqual_counts)
    elif isinstance(src, UnnestSource):
        _record_unnest_nulls(src, nullified_aliases, out, unqual_counts)
    else:
        assert isinstance(src, FuncSource)
        _record_func_nulls(src, nullified_aliases, out, unqual_counts)


def _record_unnest_nulls(
    src: UnnestSource,
    nullified_aliases: frozenset[str],
    out: dict[tuple[str | None, str], bool | None],
    unqual_counts: dict[str, int],
) -> None:
    is_outer = src.alias_name in nullified_aliases
    for cname, vals in src.columns.items():
        sc = src._source_cols.get(cname)
        val: bool | None = (
            True
            if (is_outer or None in vals or (sc is not None and sc.nullable))
            else (False if vals else None)
        )
        _put_col_null(src.alias_name, cname, val, out, unqual_counts)
    if src.with_ordinality:
        out[(src.alias_name, "ord")] = is_outer


def _record_func_nulls(
    src: FuncSource,
    nullified_aliases: frozenset[str],
    out: dict[tuple[str | None, str], bool | None],
    unqual_counts: dict[str, int],
) -> None:
    is_outer = src.alias_name in nullified_aliases
    for cname, _ in src.column_defs:
        sc = src._projected_col_defs.get(cname)
        val: bool | None = True if is_outer else (sc.nullable if sc is not None else None)
        _put_col_null(src.alias_name, cname, val, out, unqual_counts)
    if src.with_ordinality:
        out[(src.alias_name, "ord")] = is_outer


def _record_lateral_nulls(
    laterals: tuple[LateralJoinSpec, ...],
    nullified: frozenset[str],
    col_nulls: dict[tuple[str | None, str], bool | None],
) -> None:
    for lat in laterals:
        is_outer = lat.source.alias_name in nullified
        for cname in lat.source._projected_cols:
            sc = lat.source._projected_col_defs.get(cname)
            base_n = lat.source._projected_nulls.get(cname, sc.nullable if sc is not None else None)
            col_nulls[(lat.source.alias_name, cname)] = True if is_outer else base_n


def _build_select_null_env(sel: SelectLike) -> _ProjNullEnv:
    joins = tuple(j for j in sel.joins if isinstance(j, JoinSpec))
    laterals = tuple(lat for lat in sel.laterals if isinstance(lat, LateralJoinSpec))
    asofs = tuple(af for af in sel.asof_joins if isinstance(af, AsofJoinSpec))
    knns = tuple(kn for kn in sel.knn_joins if isinstance(kn, KnnJoinSpec))
    nullified = outer_join_nullified_aliases(sel.source, joins, laterals, asofs, knns)
    col_nulls: dict[tuple[str | None, str], bool | None] = {}
    counts: dict[str, int] = {}
    sources = (
        *([] if sel.source is None else [sel.source]),
        *(j.target for j in joins),
        *(af.target for af in asofs),
        *(kn.target for kn in knns),
    )
    for src in sources:
        _record_source_nulls(src, nullified, col_nulls, counts)
    _record_lateral_nulls(laterals, nullified, col_nulls)
    for cname, cnt in counts.items():
        if cnt > 1:
            col_nulls.pop((None, cname), None)
    return _ProjNullEnv(
        col_nulls=col_nulls,
        nullified_aliases=nullified,
        grouping_null_cols=_grouping_nullified_cols(sel.group_by_items),
        default_alias=source_alias_name(sel.source) if sel.source is not None else None,
    )


def _strict_seq_null(nodes: Sequence[ExprNode], env: _ProjNullEnv) -> bool | None:
    states = [_node_can_be_null(n, env) for n in nodes]
    if any(s is True for s in states):
        return True
    return False if all(s is False for s in states) else None


def _col_node_null(node: ColNode, env: _ProjNullEnv) -> bool | None:
    tbl = node.table or env.default_alias
    if tbl is not None and tbl in env.nullified_aliases:
        return True
    if (tbl, node.name) in env.grouping_null_cols or (None, node.name) in env.grouping_null_cols:
        return True
    if (tbl, node.name) in env.col_nulls:
        return env.col_nulls[(tbl, node.name)]
    return env.col_nulls.get((None, node.name))


def _lit_node_null(node: LitNode, _env: _ProjNullEnv) -> bool:
    return bool(node.is_null_lit or node.value is None)


def _never_null_node(_node: ExprNode, _env: _ProjNullEnv) -> bool:
    return False


def _always_null_node(_node: ExprNode, _env: _ProjNullEnv) -> bool:
    return True


def _strict_node_null(node: ExprNode, env: _ProjNullEnv) -> bool | None:
    return _strict_seq_null(node.children(), env)


def _in_subquery_null(node: InSubqueryNode, env: _ProjNullEnv) -> bool | None:
    left_n = _node_can_be_null(node.left, env)
    if node.negated:
        return True if left_n is True else None
    return left_n


def _subscript_null(node: SubscriptNode, env: _ProjNullEnv) -> bool | None:
    return _node_can_be_null(node.expr, env) if node.is_slice else True


def _case_node_null(node: CaseNode, env: _ProjNullEnv) -> bool | None:
    if node.else_expr is None:
        return True
    results = [*(r for _, r in node.whens), node.else_expr]
    return _strict_seq_null(results, env)


def _is_range_arg(node: ExprNode) -> bool:
    pt = node.node_pg_type()
    return pt is not None and pt.lower().endswith("range")


def _lag_lead_null(args: tuple[ExprNode, ...], env: _ProjNullEnv) -> bool | None:
    if len(args) < 3:
        return True
    return _strict_seq_null((args[0], args[2]), env)


def _builtin_null_by_rule(
    nb: str, kind: str, args: tuple[ExprNode, ...], env: _ProjNullEnv
) -> bool | None:
    if nb == "never_null":
        return False
    if nb == "all_args_nullable":
        states = [_node_can_be_null(a, env) for a in args]
        if any(s is False for s in states):
            return False
        return True if (states and all(s is True for s in states)) else None
    if nb == "first_arg_nullable":
        return _node_can_be_null(args[0], env) if args else None
    if nb == "strict_any_arg_null":
        return _strict_seq_null(args, env)
    return True if kind in ("aggregate", "window") else None


def _func_node_null(node: FuncNode, env: _ProjNullEnv) -> bool | None:
    if node.niladic:
        return node.name.upper() == "CURRENT_SCHEMA"
    bare = node.name.rsplit(".", 1)[-1].lower()
    if bare in ("ntile", "ts_headline"):
        return _strict_seq_null(node.args, env)
    if bare in ("lower", "upper") and len(node.args) == 1 and _is_range_arg(node.args[0]):
        return True
    if bare in ("lag", "lead"):
        return _lag_lead_null(node.args, env)
    if bare in _KNOWN_NULLABLE_SCALAR_BUILTINS:
        return True
    builtin = lookup_builtin_func(bare)
    return (
        None
        if builtin is None
        else _builtin_null_by_rule(builtin.nullability, builtin.kind, node.args, env)
    )


_NULL_NODE_DISPATCH: dict[type[ExprNode], Callable[..., bool | None]] = {
    ColNode: _col_node_null,
    LitNode: _lit_node_null,
    IsNullNode: _never_null_node,
    IsBoolNode: _never_null_node,
    IsDistinctNode: _never_null_node,
    ExistsNode: _never_null_node,
    CurrvalNode: _never_null_node,
    SubqueryNode: _always_null_node,
    InSubqueryNode: _in_subquery_null,
    SubscriptNode: _subscript_null,
    FilterNode: lambda n, e: _node_can_be_null(n.agg, e),
    WindowNode: lambda n, e: _node_can_be_null(n.expr, e),
    CaseNode: _case_node_null,
    FuncNode: _func_node_null,
    UnaryOpNode: _strict_node_null,
    BinaryOpNode: _strict_node_null,
    CompareNode: _strict_node_null,
    InAnyNode: _strict_node_null,
    BetweenNode: _strict_node_null,
    LikeNode: _strict_node_null,
    BoolCombineNode: _strict_node_null,
    CastNode: _strict_node_null,
    CollateNode: _strict_node_null,
    ExtractNode: _strict_node_null,
    AtTimeZoneNode: _strict_node_null,
}


def _node_can_be_null(node: ExprNode, env: _ProjNullEnv) -> bool | None:
    handler = _NULL_NODE_DISPATCH.get(type(node))
    return handler(node, env) if handler is not None else None


def _col_base_null(col: ColBase, env: _ProjNullEnv) -> bool:
    alias = col.table_alias or (source_alias_name(col.owner) if col.owner is not None else None)
    if alias is not None and alias in env.nullified_aliases:
        return True
    if (alias, col.name) in env.grouping_null_cols or (None, col.name) in env.grouping_null_cols:
        return True
    return col.nullable


def _named_expr_null(item: NamedExpr[object], env: _ProjNullEnv) -> bool | None:
    assert isinstance(item.node, ColNode)
    resolved = _col_node_null(item.node, env)
    if resolved is not None:
        return resolved
    sc = item_source_col(item)
    return sc.nullable if sc is not None else None


def _ref_or_expr_item_null(item: object, env: _ProjNullEnv) -> bool | None:
    if isinstance(item, ParamRef):
        return type(None) in split_union_members(item.py_type)
    if isinstance(item, MergeActionRef):
        return False
    return _node_can_be_null(item.node, env) if isinstance(item, ExprBase) else None


def _item_can_be_null(item: object, env: _ProjNullEnv) -> bool | None:
    if isinstance(item, ColBase):
        return _col_base_null(item, env)
    if isinstance(item, AliasedExpr):
        return _item_can_be_null(item.inner, env)
    if isinstance(item, NamedExpr):
        return _named_expr_null(item, env)
    return _ref_or_expr_item_null(item, env)


def infer_select_nullability(sel: SelectLike) -> list[bool | None]:
    """Infer ordered `bool | None` nullability flags for a `Select` projection."""
    env = _build_select_null_env(sel)
    if sel.explicit_columns or sel.source is None:
        return [_item_can_be_null(item, env) for item in sel.explicit_columns]
    entries = source_projected_entries(sel.source)
    src_alias = source_alias_name(sel.source)
    out: list[bool | None] = []
    for cname, _, scol in entries:
        if cname is not None and (
            (src_alias, cname) in env.grouping_null_cols or (None, cname) in env.grouping_null_cols
        ):
            out.append(True)
        else:
            def_n = scol.nullable if scol is not None else None
            out.append(env.col_nulls.get((src_alias, cname), def_n))
    return out


_EMPTY_NULL_ENV = _ProjNullEnv(
    col_nulls={}, nullified_aliases=frozenset(), grouping_null_cols=frozenset()
)


def _returning_item_nulls(
    item: object, *, old_always_null: bool, new_always_null: bool
) -> list[bool | None]:
    if is_concrete_table(item):
        meta = unwrap_table_cls(item).__pg_meta__
        res: list[bool | None] = [col.nullable for col in meta.columns.values()]
        if meta.optimistic_lock and "xmin" not in meta.columns:
            res.append(False)
        return res
    if isinstance(item, OldRef):
        return [True if old_always_null else item.col.nullable]
    if isinstance(item, NewRef):
        return [True if new_always_null else item.col.nullable]
    return [_item_can_be_null(item, _EMPTY_NULL_ENV)]


def infer_returning_nullability(stmt_cls_name: str, items: Sequence[object]) -> list[bool | None]:
    """Infer ordered `bool | None` nullability flags for a DML `RETURNING` projection."""
    old_null = stmt_cls_name in ("Insert", "InsertMany", "InsertFromSelect", "Merge")
    new_null = stmt_cls_name in ("Delete", "Merge")
    out: list[bool | None] = []
    for item in items:
        out.extend(_returning_item_nulls(item, old_always_null=old_null, new_always_null=new_null))
    return out
