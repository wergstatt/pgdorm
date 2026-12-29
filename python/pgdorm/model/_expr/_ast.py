"""Unified algebraic `ExprNode` AST dataclasses for PostgreSQL expressions."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol

from pgdorm.enums import ExtractField
from pgdorm.model._expr._setting import WindowFrame


@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySubqueryCheck:
    """Metadata for a subquery inside an RLS policy (used for index & closed-world linting)."""

    schema: str | None
    table: str
    is_correlated: bool
    filtered_cols: tuple[str, ...] = ()
    allow_seq_scan_reason: str | None = None

    @property
    def correlated(self) -> bool:
        return self.is_correlated


class SupportsExprNode(Protocol):
    """Structural protocol for AST wrappers convertible to an algebraic `ExprNode`."""

    def to_expr_node(self) -> ExprNode: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class OrderSpec:
    """Ordering item (`expr ASC|DESC [NULLS FIRST|LAST]`)."""

    expr: SupportsExprNode
    descending: bool = False
    nulls_first: bool | None = None
    nulls_last: bool | None = None

    def __post_init__(self) -> None:
        if self.nulls_first and self.nulls_last:
            raise ValueError("Cannot specify both nulls_first=True and nulls_last=True")


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncCallOptions:
    """Bundled optional knobs for `build_func_expr` (keeps parameter count <= 8)."""

    pg_type: str | None = None
    named_args: tuple[tuple[str, object], ...] = ()
    distinct: bool = False
    order_by: tuple[OrderSpec, ...] = ()
    within_group: tuple[OrderSpec, ...] = ()
    filter_expr: object = None
    is_aggregate: bool = False
    is_window: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ExprNode:
    """Base class for all algebraic SQL expression AST nodes."""

    def to_expr_node(self) -> ExprNode:
        return self

    def children(self) -> tuple[ExprNode, ...]:
        return ()

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> ExprNode:
        _ = fn
        return self

    def node_pg_type(self) -> str | None:
        return None


@dataclass(frozen=True, kw_only=True, slots=True)
class ColNode(ExprNode):
    table: str | None = None
    schema: str | None = None
    name: str
    pg_type: str | None = None
    is_system: bool = False

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class LitNode(ExprNode):
    value: object
    pg_type: str | None = None
    is_null_lit: bool = False
    is_inline: bool = False

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class ParamNode(ExprNode):
    name: str
    pg_type: str
    binder: object = None

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class UnaryOpNode(ExprNode):
    op: str  # "-" | "NOT"
    operand: ExprNode

    def children(self) -> tuple[ExprNode, ...]:
        return (self.operand,)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> UnaryOpNode:
        return replace(self, operand=fn(self.operand))


@dataclass(frozen=True, kw_only=True, slots=True)
class BinaryOpNode(ExprNode):
    op: str
    left: ExprNode
    right: ExprNode

    def children(self) -> tuple[ExprNode, ...]:
        return (self.left, self.right)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> BinaryOpNode:
        return replace(self, left=fn(self.left), right=fn(self.right))


@dataclass(frozen=True, kw_only=True, slots=True)
class BoolCombineNode(ExprNode):
    op: str  # "AND" | "OR"
    items: tuple[ExprNode, ...]

    def children(self) -> tuple[ExprNode, ...]:
        return self.items

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> BoolCombineNode:
        return replace(self, items=tuple(fn(i) for i in self.items))


@dataclass(frozen=True, kw_only=True, slots=True)
class CompareNode(ExprNode):
    op: str  # "=" | "<>" | "<" | "<=" | ">" | ">="
    left: ExprNode
    right: ExprNode

    def children(self) -> tuple[ExprNode, ...]:
        return (self.left, self.right)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> CompareNode:
        return replace(self, left=fn(self.left), right=fn(self.right))


@dataclass(frozen=True, kw_only=True, slots=True)
class InAnyNode(ExprNode):
    left: ExprNode
    right: ExprNode
    negated: bool = False

    def children(self) -> tuple[ExprNode, ...]:
        return (self.left, self.right)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> InAnyNode:
        return replace(self, left=fn(self.left), right=fn(self.right))


@dataclass(frozen=True, kw_only=True, slots=True)
class BetweenNode(ExprNode):
    expr: ExprNode
    low: ExprNode
    high: ExprNode
    negated: bool = False

    def children(self) -> tuple[ExprNode, ...]:
        return (self.expr, self.low, self.high)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> BetweenNode:
        return replace(self, expr=fn(self.expr), low=fn(self.low), high=fn(self.high))


@dataclass(frozen=True, kw_only=True, slots=True)
class LikeNode(ExprNode):
    expr: ExprNode
    pattern: ExprNode
    ilike: bool = False
    negated: bool = False
    escape: ExprNode | None = None

    def children(self) -> tuple[ExprNode, ...]:
        if self.escape is not None:
            return (self.expr, self.pattern, self.escape)
        return (self.expr, self.pattern)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> LikeNode:
        return replace(
            self,
            expr=fn(self.expr),
            pattern=fn(self.pattern),
            escape=fn(self.escape) if self.escape is not None else None,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class IsNullNode(ExprNode):
    expr: ExprNode
    negated: bool = False

    def children(self) -> tuple[ExprNode, ...]:
        return (self.expr,)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> IsNullNode:
        return replace(self, expr=fn(self.expr))


@dataclass(frozen=True, kw_only=True, slots=True)
class IsBoolNode(ExprNode):
    expr: ExprNode
    value: bool
    negated: bool = False

    def children(self) -> tuple[ExprNode, ...]:
        return (self.expr,)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> IsBoolNode:
        return replace(self, expr=fn(self.expr))


@dataclass(frozen=True, kw_only=True, slots=True)
class IsDistinctNode(ExprNode):
    left: ExprNode
    right: ExprNode
    negated: bool = False

    def children(self) -> tuple[ExprNode, ...]:
        return (self.left, self.right)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> IsDistinctNode:
        return replace(self, left=fn(self.left), right=fn(self.right))


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncNode(ExprNode):
    name: str
    args: tuple[ExprNode, ...] = ()
    named_args: tuple[tuple[str, ExprNode], ...] = ()
    distinct: bool = False
    order_by: tuple[OrderSpec, ...] = ()
    within_group: tuple[OrderSpec, ...] = ()
    star: bool = False
    is_aggregate: bool = False
    is_window: bool = False
    niladic: bool = False

    def children(self) -> tuple[ExprNode, ...]:
        if not self.named_args:
            return self.args
        return (*self.args, *(v for _, v in self.named_args))

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> FuncNode:
        return replace(
            self,
            args=tuple(fn(a) for a in self.args),
            named_args=tuple((k, fn(v)) for k, v in self.named_args),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SubscriptNode(ExprNode):
    expr: ExprNode
    index: ExprNode | None = None
    upper: ExprNode | None = None
    is_slice: bool = False
    pg_type: str | None = None

    def children(self) -> tuple[ExprNode, ...]:
        out: list[ExprNode] = [self.expr]
        if self.index is not None:
            out.append(self.index)
        if self.upper is not None:
            out.append(self.upper)
        return tuple(out)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> SubscriptNode:
        return replace(
            self,
            expr=fn(self.expr),
            index=fn(self.index) if self.index is not None else None,
            upper=fn(self.upper) if self.upper is not None else None,
        )

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class FilterNode(ExprNode):
    agg: ExprNode
    predicate: ExprNode

    def children(self) -> tuple[ExprNode, ...]:
        return (self.agg, self.predicate)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> FilterNode:
        return replace(self, agg=fn(self.agg), predicate=fn(self.predicate))


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowNode(ExprNode):
    expr: ExprNode
    partition_by: tuple[ExprNode, ...] = ()
    order_by: tuple[OrderSpec, ...] = ()
    frame: WindowFrame | None = None

    def children(self) -> tuple[ExprNode, ...]:
        return (self.expr, *self.partition_by)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> WindowNode:
        return replace(
            self,
            expr=fn(self.expr),
            partition_by=tuple(fn(p) for p in self.partition_by),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CastNode(ExprNode):
    expr: ExprNode
    pg_type: str

    def children(self) -> tuple[ExprNode, ...]:
        return (self.expr,)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> CastNode:
        return replace(self, expr=fn(self.expr))

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtractNode(ExprNode):
    field: ExtractField
    expr: ExprNode

    def children(self) -> tuple[ExprNode, ...]:
        return (self.expr,)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> ExtractNode:
        return replace(self, expr=fn(self.expr))


@dataclass(frozen=True, kw_only=True, slots=True)
class CaseNode(ExprNode):
    whens: tuple[tuple[ExprNode, ExprNode], ...]
    else_expr: ExprNode | None = None

    def children(self) -> tuple[ExprNode, ...]:
        flat = tuple(x for pair in self.whens for x in pair)
        return (*flat, self.else_expr) if self.else_expr is not None else flat

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> CaseNode:
        return replace(
            self,
            whens=tuple((fn(c), fn(r)) for c, r in self.whens),
            else_expr=fn(self.else_expr) if self.else_expr is not None else None,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TupleNode(ExprNode):
    items: tuple[ExprNode, ...]

    def children(self) -> tuple[ExprNode, ...]:
        return self.items

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> TupleNode:
        return replace(self, items=tuple(fn(i) for i in self.items))


@dataclass(frozen=True, kw_only=True, slots=True)
class CollateNode(ExprNode):
    expr: ExprNode
    collation: str

    def children(self) -> tuple[ExprNode, ...]:
        return (self.expr,)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> CollateNode:
        return replace(self, expr=fn(self.expr))


@dataclass(frozen=True, kw_only=True, slots=True)
class AtTimeZoneNode(ExprNode):
    expr: ExprNode
    tz: ExprNode

    def children(self) -> tuple[ExprNode, ...]:
        return (self.expr, self.tz)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> AtTimeZoneNode:
        return replace(self, expr=fn(self.expr), tz=fn(self.tz))


@dataclass(frozen=True, kw_only=True, slots=True)
class ExcludedNode(ExprNode):
    name: str
    pg_type: str | None = None

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class OldNewNode(ExprNode):
    qualifier: str
    name: str
    pg_type: str | None = None

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class CurrvalNode(ExprNode):
    schema: str | None
    table: str
    column: str


@dataclass(frozen=True, kw_only=True, slots=True)
class SubqueryNode(ExprNode):
    payload: object
    pg_type: str | None = None
    policy_sql: str | None = None
    policy_checks: tuple[PolicySubqueryCheck, ...] = ()

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class ExistsNode(ExprNode):
    payload: object
    negated: bool = False
    policy_sql: str | None = None
    policy_checks: tuple[PolicySubqueryCheck, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class InSubqueryNode(ExprNode):
    left: ExprNode
    payload: object
    negated: bool = False
    policy_sql: str | None = None
    policy_checks: tuple[PolicySubqueryCheck, ...] = ()

    def children(self) -> tuple[ExprNode, ...]:
        return (self.left,)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> InSubqueryNode:
        return replace(self, left=fn(self.left))


__all__ = [
    "AtTimeZoneNode",
    "BetweenNode",
    "BinaryOpNode",
    "BoolCombineNode",
    "CaseNode",
    "CastNode",
    "ColNode",
    "CollateNode",
    "CompareNode",
    "CurrvalNode",
    "ExcludedNode",
    "ExistsNode",
    "ExprNode",
    "ExtractNode",
    "FilterNode",
    "FuncCallOptions",
    "FuncNode",
    "InAnyNode",
    "InSubqueryNode",
    "IsBoolNode",
    "IsDistinctNode",
    "IsNullNode",
    "LikeNode",
    "LitNode",
    "OldNewNode",
    "OrderSpec",
    "ParamNode",
    "PolicySubqueryCheck",
    "SubqueryNode",
    "SubscriptNode",
    "SupportsExprNode",
    "TupleNode",
    "UnaryOpNode",
    "WindowNode",
]
