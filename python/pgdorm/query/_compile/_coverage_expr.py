"""Expression-level SQL AST branch extraction with 3VL pruning and short-circuit guards."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from pgdorm.enums import SqlBranchKind
from pgdorm.model import (
    BoolCombineNode,
    CaseNode,
    ColNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    FilterNode,
    FuncNode,
    InAnyNode,
    InSubqueryNode,
    LitNode,
    SubqueryNode,
    Table,
    WindowNode,
)
from pgdorm.query._clauses import node_pg_type
from pgdorm.query._compile._coverage_nullability import (
    NullContext,
    is_2vl_predicate,
    is_non_null_expr,
)
from pgdorm.query._compile._coverage_types import ProbeBuilderState
from pgdorm.query._compile._writer import SqlWriter


class ProbeItem(NamedTuple):
    """One boolean probe expression paired with its branch index."""

    branch_index: int
    bool_sql: str


def _as_node(expr: object) -> ExprNode | None:
    if isinstance(expr, (ExprNode, ExprBase)):
        return expr.to_expr_node()
    return None


def expr_nodes(items: Sequence[object]) -> list[ExprNode]:
    return [n for item in items if (n := _as_node(item)) is not None]


type SubqRenderer = Callable[[SqlWriter, object, bool], str]


def _frag_sql(
    node: ExprNode, *, qualify: bool = False, subquery_renderer: SubqRenderer | None = None
) -> str:
    """Render a normalized `$1`-reindexed SQL fragment for branch diagnostics."""
    w = SqlWriter(
        qualify_cols=qualify,
        is_template=True,
        subquery_renderer=subquery_renderer,
    )
    return w.render_expr(node)


def wrap_guard(guard_sql: str | None, cond_sql: str) -> str:
    """Guard `cond_sql` with a short-circuiting `CASE WHEN <guard> THEN <cond> ELSE false END`."""
    if not guard_sql:
        return cond_sql
    return f"CASE WHEN {guard_sql} THEN {cond_sql} ELSE false END"


def combine_guard(outer: str | None, extra: str) -> str:
    if not outer:
        return extra
    return f"({outer}) AND ({extra})"


def flatten_bool_chain(node: ExprNode, op: str) -> list[ExprNode]:
    if isinstance(node, BoolCombineNode) and node.op == op:
        out: list[ExprNode] = []
        for item in node.items:
            out.extend(flatten_bool_chain(item, op))
        return out
    return [node]


def direct_children(node: ExprNode) -> list[ExprNode]:
    return list(node.children())


def contains_aggregate_or_window(node: ExprNode) -> tuple[bool, bool]:
    """Return `(has_aggregate, has_window)` anywhere inside `node`."""
    has_agg = False
    has_win = False
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, WindowNode):
            has_win = True
        elif isinstance(cur, FilterNode):
            has_agg = True
        elif isinstance(cur, FuncNode):
            has_agg = has_agg or cur.is_aggregate
            has_win = has_win or cur.is_window
        stack.extend(cur.children())
    return has_agg, has_win


def collect_subquery_nodes(node: ExprNode, out: list[ExprNode]) -> None:
    """Collect distinct `ExistsNode`/`InSubqueryNode`/`SubqueryNode` nodes inside `node`."""
    if isinstance(node, (ExistsNode, InSubqueryNode, SubqueryNode)):
        if node not in out:
            out.append(node)
        return
    for child in node.children():
        collect_subquery_nodes(child, out)


def substitute_col_exprs(node: ExprNode, subs: dict[str, ExprNode]) -> ExprNode:
    """Substitute `SET col = expr` into post-update `RETURNING` expressions for 1-RTT probing."""
    if isinstance(node, ColNode) and node.name in subs:
        return subs[node.name]
    return node.map_children(lambda c: substitute_col_exprs(c, subs))


def assignment_subs(
    assignments: Sequence[tuple[str, object]], table: type[Table]
) -> dict[str, ExprNode]:
    cols = table.__pg_meta__.columns
    subs: dict[str, ExprNode] = {}
    for col_name, val in assignments:
        node = _as_node(val)
        if node is not None:
            subs[col_name] = node
        else:
            col_obj = cols.get(col_name)
            subs[col_name] = LitNode(
                value=val, pg_type=col_obj.pg_type if col_obj is not None else None
            )
    return subs


def share_writer(
    base: SqlWriter, *, qualify: bool, alias_remap: dict[str, str] | None = None
) -> SqlWriter:
    w = SqlWriter(
        search_path=base.search_path,
        qualify_cols=qualify,
        is_template=base.is_template,
        bound_values=base.bound_values,
        subquery_renderer=base.subquery_renderer,
    )
    w.alias_remap = dict(alias_remap) if alias_remap is not None else dict(base.alias_remap)
    w.params, w.param_types, w.param_oids = base.params, base.param_types, base.param_oids
    return w


def replace_nodes_by_id(node: ExprNode, mapping: dict[int, ColNode]) -> ExprNode:
    if id(node) in mapping:
        return mapping[id(node)]
    return node.map_children(lambda c: replace_nodes_by_id(c, mapping))


def replace_nodes_by_eq(node: ExprNode, pairs: Sequence[tuple[ExprNode, ColNode]]) -> ExprNode:
    for target, replacement in pairs:
        if node == target:
            return replacement
    return node.map_children(lambda c: replace_nodes_by_eq(c, pairs))


@dataclass(frozen=True, kw_only=True, slots=True)
class ExprExtractEnv:
    """Bundled extraction context (keeps function arity <= 8)."""

    state: ProbeBuilderState
    writer: SqlWriter
    ctx: NullContext
    items: list[ProbeItem]
    subq_hook: Callable[[ExprNode, str | None], None] | None = None
    subq_aliases: dict[int, ColNode] | None = None
    skip_agg_args: bool = False
    only_agg_args: bool = False


def _render_exec(env: ExprExtractEnv, node: ExprNode) -> str:
    eff = replace_nodes_by_id(node, env.subq_aliases) if env.subq_aliases else node
    return env.writer.render_expr(eff)


def extract_predicate_branches(
    node: ExprNode,
    *,
    clause_kind: SqlBranchKind | None,
    pred_kind: SqlBranchKind,
    env: ExprExtractEnv,
    guard_sql: str | None = None,
    rollup_key: str | None = None,
) -> None:
    """Extract clause + atom predicate branches with short-circuit barriers and 3VL pruning."""
    if isinstance(node, BoolCombineNode) and node.op in ("AND", "OR"):
        atoms = flatten_bool_chain(node, node.op)
        if clause_kind is not None and len(atoms) >= 2:
            _emit_clause_pair(node, clause_kind, env, guard_sql, rollup_key)
        running_guard = guard_sql
        for idx, atom in enumerate(atoms):
            extract_predicate_branches(
                atom,
                clause_kind=None,
                pred_kind=pred_kind,
                env=env,
                guard_sql=running_guard,
                rollup_key=rollup_key,
            )
            if idx + 1 < len(atoms):
                atom_sql = _render_exec(env, atom)
                step = (
                    f"({atom_sql}) IS NOT FALSE"
                    if node.op == "AND"
                    else f"({atom_sql}) IS NOT TRUE"
                )
                running_guard = combine_guard(running_guard, step)
        return
    _extract_single_predicate_atom(node, pred_kind, env, guard_sql, rollup_key)


def _emit_clause_pair(
    node: ExprNode,
    clause_kind: SqlBranchKind,
    env: ExprExtractEnv,
    guard_sql: str | None,
    rollup_key: str | None,
) -> None:
    did = env.state.next_decision_id()
    full_sql = _render_exec(env, node)
    frag = _frag_sql(
        node, qualify=env.writer.qualify_cols, subquery_renderer=env.writer.subquery_renderer
    )
    b_kept = env.state.add_branch(
        kind=clause_kind.value,
        outcome="kept",
        sql_fragment=frag,
        description=f"{clause_kind.value} `{frag}` kept",
        decision_id=did,
        rollup_key=rollup_key,
    )
    b_filt = env.state.add_branch(
        kind=clause_kind.value,
        outcome="filtered_out",
        sql_fragment=frag,
        description=f"{clause_kind.value} `{frag}` filtered out",
        decision_id=did,
        rollup_key=rollup_key,
    )
    env.items.append(ProbeItem(b_kept.index, wrap_guard(guard_sql, f"({full_sql}) IS TRUE")))
    env.items.append(ProbeItem(b_filt.index, wrap_guard(guard_sql, f"({full_sql}) IS NOT TRUE")))


def _extract_single_predicate_atom(
    node: ExprNode,
    pred_kind: SqlBranchKind,
    env: ExprExtractEnv,
    guard_sql: str | None,
    rollup_key: str | None,
) -> None:
    expr_sql = _render_exec(env, node)
    frag = _frag_sql(
        node, qualify=env.writer.qualify_cols, subquery_renderer=env.writer.subquery_renderer
    )
    did = env.state.next_decision_id()
    b_t = env.state.add_branch(
        kind=pred_kind.value,
        outcome="true",
        sql_fragment=frag,
        description=f"predicate `{frag}` is TRUE",
        decision_id=did,
        rollup_key=rollup_key,
    )
    b_f = env.state.add_branch(
        kind=pred_kind.value,
        outcome="false",
        sql_fragment=frag,
        description=f"predicate `{frag}` is FALSE",
        decision_id=did,
        rollup_key=rollup_key,
    )
    env.items.append(ProbeItem(b_t.index, wrap_guard(guard_sql, f"({expr_sql}) IS TRUE")))
    env.items.append(ProbeItem(b_f.index, wrap_guard(guard_sql, f"({expr_sql}) IS FALSE")))
    if not is_2vl_predicate(node, env.ctx):
        b_u = env.state.add_branch(
            kind=pred_kind.value,
            outcome="unknown",
            sql_fragment=frag,
            description=f"predicate `{frag}` is UNKNOWN (NULL)",
            decision_id=did,
            rollup_key=rollup_key,
        )
        env.items.append(ProbeItem(b_u.index, wrap_guard(guard_sql, f"({expr_sql}) IS NULL")))
    if env.state.strict and isinstance(node, InAnyNode):
        _emit_array_pred_outcome(node, env, guard_sql)
    extract_value_expr_branches(node, env=env, guard_sql=guard_sql)


def _emit_array_pred_outcome(node: InAnyNode, env: ExprExtractEnv, guard_sql: str | None) -> None:
    rhs_sql = env.writer.render_expr(node.right)
    raw_pg_type = node_pg_type(node.right)
    if isinstance(raw_pg_type, str) and raw_pg_type:
        arr_t = raw_pg_type.removeprefix("custom:")
        if not arr_t.endswith("[]"):
            arr_t = f"{arr_t}[]"
        rhs_typed = f"({rhs_sql})::{arr_t}"
    else:
        rhs_typed = rhs_sql
    frag = _frag_sql(
        node, qualify=env.writer.qualify_cols, subquery_renderer=env.writer.subquery_renderer
    )
    did = env.state.next_decision_id()
    b_ne = env.state.add_branch(
        kind=SqlBranchKind.ARRAY_PRED_OUTCOME.value,
        outcome="non_empty",
        sql_fragment=frag,
        description=f"array predicate `{frag}` non-empty array",
        decision_id=did,
    )
    b_em = env.state.add_branch(
        kind=SqlBranchKind.ARRAY_PRED_OUTCOME.value,
        outcome="empty",
        sql_fragment=frag,
        description=f"array predicate `{frag}` empty array",
        decision_id=did,
    )
    env.items.append(
        ProbeItem(b_ne.index, wrap_guard(guard_sql, f"coalesce(cardinality({rhs_typed}), 0) > 0"))
    )
    env.items.append(
        ProbeItem(b_em.index, wrap_guard(guard_sql, f"coalesce(cardinality({rhs_typed}), 0) = 0"))
    )


def _extract_filter_node(node: FilterNode, env: ExprExtractEnv, guard_sql: str | None) -> None:
    if not env.only_agg_args:
        return
    pred_sql = env.writer.render_expr(node.predicate)
    plain_env = ExprExtractEnv(
        state=env.state, writer=env.writer, ctx=env.ctx, items=env.items, subq_hook=env.subq_hook
    )
    extract_predicate_branches(
        node.predicate,
        clause_kind=SqlBranchKind.AGG_FILTER_CLAUSE,
        pred_kind=SqlBranchKind.AGG_FILTER_PREDICATE,
        env=plain_env,
        guard_sql=guard_sql,
    )
    agg_guard = combine_guard(guard_sql, f"({pred_sql}) IS TRUE")
    extract_value_expr_branches(node.agg, env=env, guard_sql=agg_guard)


def _extract_special_func(node: FuncNode, env: ExprExtractEnv, guard_sql: str | None) -> bool:
    bare = node.name.rsplit(".", 1)[-1].lower()
    if bare == "coalesce" and len(node.args) >= 2:
        _extract_coalesce_node(node, env, guard_sql)
        return True
    if bare == "nullif" and len(node.args) == 2:
        _extract_nullif_node(node, env, guard_sql)
        return True
    if bare in ("greatest", "least") and len(node.args) >= 2:
        _extract_greatest_least_node(node, env, guard_sql)
        return True
    return False


def _extract_agg_args(node: FuncNode, env: ExprExtractEnv, guard_sql: str | None) -> None:
    if env.skip_agg_args:
        return
    arg_env = ExprExtractEnv(
        state=env.state,
        writer=env.writer,
        ctx=env.ctx,
        items=env.items,
        subq_hook=env.subq_hook,
    )
    for arg in node.args:
        extract_value_expr_branches(arg, env=arg_env, guard_sql=guard_sql)


def _extract_subq_or_agg(node: ExprNode, env: ExprExtractEnv, guard_sql: str | None) -> bool:
    if isinstance(node, (ExistsNode, InSubqueryNode, SubqueryNode)):
        if not env.only_agg_args:
            if isinstance(node, InSubqueryNode):
                extract_value_expr_branches(node.left, env=env, guard_sql=guard_sql)
            if env.subq_hook is not None:
                env.subq_hook(node, guard_sql)
        return True
    if isinstance(node, FilterNode):
        _extract_filter_node(node, env, guard_sql)
        return True
    if isinstance(node, FuncNode) and node.is_aggregate:
        _extract_agg_args(node, env, guard_sql)
        return True
    return False


def extract_value_expr_branches(
    node: ExprNode, *, env: ExprExtractEnv, guard_sql: str | None = None
) -> None:
    """Extract `CASE`, `COALESCE`, `NULLIF`, `GREATEST`/`LEAST`, and subquery branches."""
    if _extract_subq_or_agg(node, env, guard_sql):
        return
    if not env.only_agg_args:
        if isinstance(node, CaseNode):
            _extract_case_node(node, env, guard_sql)
            return
        if isinstance(node, FuncNode) and _extract_special_func(node, env, guard_sql):
            return
    for child in direct_children(node):
        extract_value_expr_branches(child, env=env, guard_sql=guard_sql)


def _extract_case_cond_nested(cond: ExprNode, env: ExprExtractEnv, guard_sql: str | None) -> None:
    if isinstance(cond, BoolCombineNode) and cond.op in ("AND", "OR"):
        running = guard_sql
        for atom in flatten_bool_chain(cond, cond.op):
            atom_sql = env.writer.render_expr(atom)
            _extract_case_cond_nested(atom, env, running)
            step = f"({atom_sql}) IS NOT FALSE" if cond.op == "AND" else f"({atom_sql}) IS NOT TRUE"
            running = combine_guard(running, step)
        return
    extract_value_expr_branches(cond, env=env, guard_sql=guard_sql)


def _extract_case_node(node: CaseNode, env: ExprExtractEnv, guard_sql: str | None) -> None:
    did = env.state.next_decision_id()
    prior_guard = guard_sql
    for idx, (cond, res) in enumerate(node.whens):
        _extract_case_cond_nested(cond, env, prior_guard)
        cond_sql = env.writer.render_expr(cond)
        frag = _frag_sql(
            cond, qualify=env.writer.qualify_cols, subquery_renderer=env.writer.subquery_renderer
        )
        b_when = env.state.add_branch(
            kind=SqlBranchKind.CASE_ARM.value,
            outcome=f"when[{idx}]",
            sql_fragment=frag,
            description=f"CASE WHEN[{idx}] `{frag}` taken",
            decision_id=did,
        )
        env.items.append(ProbeItem(b_when.index, wrap_guard(prior_guard, f"({cond_sql}) IS TRUE")))
        extract_value_expr_branches(
            res, env=env, guard_sql=combine_guard(prior_guard, f"({cond_sql}) IS TRUE")
        )
        prior_guard = combine_guard(prior_guard, f"({cond_sql}) IS NOT TRUE")

    else_sql = (
        _frag_sql(
            node.else_expr,
            qualify=env.writer.qualify_cols,
            subquery_renderer=env.writer.subquery_renderer,
        )
        if node.else_expr is not None
        else None
    )
    else_frag = f"ELSE {else_sql}" if else_sql is not None else "ELSE NULL"
    b_else = env.state.add_branch(
        kind=SqlBranchKind.CASE_ARM.value,
        outcome="else",
        sql_fragment=else_frag,
        description=f"CASE {else_frag} taken",
        decision_id=did,
    )
    env.items.append(ProbeItem(b_else.index, wrap_guard(prior_guard, "true")))
    if node.else_expr is not None:
        extract_value_expr_branches(node.else_expr, env=env, guard_sql=prior_guard)


def _extract_coalesce_node(node: FuncNode, env: ExprExtractEnv, guard_sql: str | None) -> None:
    did = env.state.next_decision_id()
    prior_guard = guard_sql
    any_non_null = False
    for idx, arg in enumerate(node.args):
        arg_sql = env.writer.render_expr(arg)
        frag = _frag_sql(
            arg, qualify=env.writer.qualify_cols, subquery_renderer=env.writer.subquery_renderer
        )
        b_arg = env.state.add_branch(
            kind=SqlBranchKind.COALESCE_ARG.value,
            outcome=f"arg[{idx}]",
            sql_fragment=frag,
            description=f"COALESCE arg[{idx}] `{frag}` selected",
            decision_id=did,
        )
        env.items.append(
            ProbeItem(b_arg.index, wrap_guard(prior_guard, f"({arg_sql}) IS NOT NULL"))
        )
        extract_value_expr_branches(arg, env=env, guard_sql=prior_guard)
        if is_non_null_expr(arg, env.ctx):
            any_non_null = True
            break
        prior_guard = combine_guard(prior_guard, f"({arg_sql}) IS NULL")
    if not any_non_null:
        frag = _frag_sql(
            node, qualify=env.writer.qualify_cols, subquery_renderer=env.writer.subquery_renderer
        )
        b_all = env.state.add_branch(
            kind=SqlBranchKind.COALESCE_ARG.value,
            outcome="all_null",
            sql_fragment=frag,
            description=f"COALESCE `{frag}` all arguments NULL",
            decision_id=did,
        )
        env.items.append(ProbeItem(b_all.index, wrap_guard(prior_guard, "true")))


def _extract_nullif_node(node: FuncNode, env: ExprExtractEnv, guard_sql: str | None) -> None:
    lhs, rhs = node.args[0], node.args[1]
    extract_value_expr_branches(lhs, env=env, guard_sql=guard_sql)
    extract_value_expr_branches(rhs, env=env, guard_sql=guard_sql)
    lhs_sql = env.writer.render_expr(lhs)
    rhs_sql = env.writer.render_expr(rhs)
    frag = _frag_sql(
        node, qualify=env.writer.qualify_cols, subquery_renderer=env.writer.subquery_renderer
    )
    did = env.state.next_decision_id()
    b_eq = env.state.add_branch(
        kind=SqlBranchKind.NULLIF_OUTCOME.value,
        outcome="equal",
        sql_fragment=frag,
        description=f"`{frag}` arguments equal (returns NULL)",
        decision_id=did,
    )
    b_ne = env.state.add_branch(
        kind=SqlBranchKind.NULLIF_OUTCOME.value,
        outcome="not_equal",
        sql_fragment=frag,
        description=f"`{frag}` arguments not equal",
        decision_id=did,
    )
    env.items.append(
        ProbeItem(b_eq.index, wrap_guard(guard_sql, f"(({lhs_sql}) = ({rhs_sql})) IS TRUE"))
    )
    env.items.append(
        ProbeItem(b_ne.index, wrap_guard(guard_sql, f"(({lhs_sql}) = ({rhs_sql})) IS NOT TRUE"))
    )


def _extract_greatest_least_node(
    node: FuncNode, env: ExprExtractEnv, guard_sql: str | None
) -> None:
    full_sql = env.writer.render_expr(node)
    did = env.state.next_decision_id()
    for idx, arg in enumerate(node.args):
        extract_value_expr_branches(arg, env=env, guard_sql=guard_sql)
        arg_sql = env.writer.render_expr(arg)
        frag = _frag_sql(
            arg, qualify=env.writer.qualify_cols, subquery_renderer=env.writer.subquery_renderer
        )
        b_arg = env.state.add_branch(
            kind=SqlBranchKind.GREATEST_LEAST_ARG.value,
            outcome=f"arg[{idx}]",
            sql_fragment=frag,
            description=f"{node.name.upper()} arg[{idx}] `{frag}` wins",
            decision_id=did,
        )
        cond = f"(({arg_sql}) IS NOT NULL AND (({arg_sql}) = ({full_sql})) IS TRUE)"
        env.items.append(ProbeItem(b_arg.index, wrap_guard(guard_sql, cond)))


__all__ = [
    "ExprExtractEnv",
    "ProbeItem",
    "SubqRenderer",
    "_as_node",
    "_frag_sql",
    "assignment_subs",
    "collect_subquery_nodes",
    "combine_guard",
    "contains_aggregate_or_window",
    "direct_children",
    "expr_nodes",
    "extract_predicate_branches",
    "extract_value_expr_branches",
    "flatten_bool_chain",
    "replace_nodes_by_eq",
    "replace_nodes_by_id",
    "share_writer",
    "substitute_col_exprs",
    "wrap_guard",
]
