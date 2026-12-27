"""Unified algebraic `ExprNode` AST dataclasses (zero PyO3 FFI boundary)."""

from dataclasses import dataclass

from pgdorm.enums import ExtractField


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


@dataclass(frozen=True, kw_only=True, slots=True)
class ExprNode:
    """Base class for all algebraic SQL expression AST nodes."""


@dataclass(frozen=True, kw_only=True, slots=True)
class ColNode(ExprNode):
    table: str | None = None
    schema: str | None = None
    name: str
    pg_type: str | None = None
    is_system: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class LitNode(ExprNode):
    value: object
    pg_type: str | None = None
    is_null_lit: bool = False
    is_inline: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ParamNode(ExprNode):
    name: str
    pg_type: str
    binder: object = None


@dataclass(frozen=True, kw_only=True, slots=True)
class UnaryOpNode(ExprNode):
    op: str  # "-" | "NOT"
    operand: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True)
class BinaryOpNode(ExprNode):
    op: str
    left: ExprNode
    right: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True)
class BoolCombineNode(ExprNode):
    op: str  # "AND" | "OR"
    items: tuple[ExprNode, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class CompareNode(ExprNode):
    op: str  # "=" | "<>" | "<" | "<=" | ">" | ">="
    left: ExprNode
    right: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True)
class InAnyNode(ExprNode):
    left: ExprNode
    right: ExprNode
    negated: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class BetweenNode(ExprNode):
    expr: ExprNode
    low: ExprNode
    high: ExprNode
    negated: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class LikeNode(ExprNode):
    expr: ExprNode
    pattern: ExprNode
    ilike: bool = False
    negated: bool = False
    escape: ExprNode | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class IsNullNode(ExprNode):
    expr: ExprNode
    negated: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class IsBoolNode(ExprNode):
    expr: ExprNode
    value: bool
    negated: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class IsDistinctNode(ExprNode):
    left: ExprNode
    right: ExprNode
    negated: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncNode(ExprNode):
    name: str
    args: tuple[ExprNode, ...] = ()
    distinct: bool = False
    order_by: tuple[object, ...] = ()
    within_group: tuple[object, ...] = ()
    star: bool = False
    is_aggregate: bool = False
    is_window: bool = False
    niladic: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class FilterNode(ExprNode):
    agg: ExprNode
    predicate: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowNode(ExprNode):
    expr: ExprNode
    partition_by: tuple[ExprNode, ...] = ()
    order_by: tuple[object, ...] = ()
    frame: object = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CastNode(ExprNode):
    expr: ExprNode
    pg_type: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtractNode(ExprNode):
    field: ExtractField
    expr: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True)
class CaseNode(ExprNode):
    whens: tuple[tuple[ExprNode, ExprNode], ...]
    else_expr: ExprNode | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class TupleNode(ExprNode):
    items: tuple[ExprNode, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class CollateNode(ExprNode):
    expr: ExprNode
    collation: str


@dataclass(frozen=True, kw_only=True, slots=True)
class AtTimeZoneNode(ExprNode):
    expr: ExprNode
    tz: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True)
class TableRowNode(ExprNode):
    table: str
    schema: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ExcludedNode(ExprNode):
    name: str
    pg_type: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class OldNewNode(ExprNode):
    qualifier: str
    name: str
    pg_type: str | None = None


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
    "FuncNode",
    "InAnyNode",
    "InSubqueryNode",
    "IsBoolNode",
    "IsDistinctNode",
    "IsNullNode",
    "LikeNode",
    "LitNode",
    "OldNewNode",
    "ParamNode",
    "PolicySubqueryCheck",
    "SubqueryNode",
    "TableRowNode",
    "TupleNode",
    "UnaryOpNode",
    "WindowNode",
]
