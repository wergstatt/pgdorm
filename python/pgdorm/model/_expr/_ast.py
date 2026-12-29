"""Unified algebraic `ExprNode` AST dataclasses for PostgreSQL expressions."""

from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from operator import attrgetter
from typing import Protocol, Self, get_type_hints

from pgdorm.enums import ExtractField
from pgdorm.model._expr._setting import WindowFrame


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class OrderSpec:
    """Ordering item (`expr ASC|DESC [NULLS FIRST|LAST]`)."""

    expr: SupportsExprNode
    descending: bool = False
    nulls_first: bool | None = None
    nulls_last: bool | None = None

    def __post_init__(self) -> None:
        if self.nulls_first and self.nulls_last:
            raise ValueError("Cannot specify both nulls_first=True and nulls_last=True")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, OrderSpec):
            return NotImplemented
        return (
            self.expr.to_expr_node(),
            self.descending,
            self.nulls_first,
            self.nulls_last,
        ) == (
            other.expr.to_expr_node(),
            other.descending,
            other.nulls_first,
            other.nulls_last,
        )

    def __hash__(self) -> int:
        return hash((self.expr.to_expr_node(), self.descending, self.nulls_first, self.nulls_last))


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ExprNode:
    """Base class for all algebraic SQL expression AST nodes."""

    def to_expr_node(self) -> ExprNode:
        return self

    def children(self) -> tuple[ExprNode, ...]:
        cls = type(self)
        fn = _CHILDREN_CACHE.get(cls)
        if fn is None:
            _build_node_traversal(cls)
            fn = _CHILDREN_CACHE[cls]
        return fn(self)

    def map_children(self, fn: Callable[[ExprNode], ExprNode]) -> Self:
        cls = type(self)
        mapper = _MAP_CACHE.get(cls)
        if mapper is None:
            _build_node_traversal(cls)
            mapper = _MAP_CACHE[cls]
        out = mapper(self, fn)
        assert isinstance(out, cls)
        return out

    def node_pg_type(self) -> str | None:
        return None


_KIND_NODE = 0
_KIND_OPT_NODE = 1
_KIND_NODE_TUPLE = 2
_KIND_NAMED_PAIRS = 3
_KIND_NODE_PAIRS = 4
_KIND_ORDER_SPECS = 5

type _ChildrenFn = Callable[[ExprNode], tuple[ExprNode, ...]]
type _MapChildrenFn = Callable[[ExprNode, Callable[[ExprNode], ExprNode]], ExprNode]
type _FieldGetter = Callable[[ExprNode], object]

_CHILDREN_CACHE: dict[type[ExprNode], _ChildrenFn] = {}
_MAP_CACHE: dict[type[ExprNode], _MapChildrenFn] = {}

_FIELD_HINT_KINDS: dict[object, int] = {
    ExprNode: _KIND_NODE,
    ExprNode | None: _KIND_OPT_NODE,
    tuple[ExprNode, ...]: _KIND_NODE_TUPLE,
    tuple[tuple[str, ExprNode], ...]: _KIND_NAMED_PAIRS,
    tuple[tuple[ExprNode, ExprNode], ...]: _KIND_NODE_PAIRS,
    tuple[OrderSpec, ...]: _KIND_ORDER_SPECS,
}


def _empty_children(_node: ExprNode) -> tuple[ExprNode, ...]:
    return ()


def _identity_map[N: ExprNode](node: N, _fn: Callable[[ExprNode], ExprNode]) -> N:
    return node


def _append_field_children(kind: int, val: object, out: list[ExprNode]) -> None:
    if kind == _KIND_NODE:
        assert isinstance(val, ExprNode)
        out.append(val)
    elif kind == _KIND_OPT_NODE:
        if isinstance(val, ExprNode):
            out.append(val)
    elif kind == _KIND_NODE_TUPLE:
        assert isinstance(val, tuple)
        out.extend(val)
    elif kind == _KIND_NAMED_PAIRS:
        assert isinstance(val, tuple)
        out.extend(v for _, v in val)
    elif kind == _KIND_NODE_PAIRS:
        assert isinstance(val, tuple)
        out.extend(x for pair in val for x in pair)
    else:
        assert isinstance(val, tuple)
        out.extend(spec.expr.to_expr_node() for spec in val)


def _map_field_value(kind: int, val: object, fn: Callable[[ExprNode], ExprNode]) -> object:
    if kind == _KIND_NODE:
        assert isinstance(val, ExprNode)
        return fn(val)
    if kind == _KIND_OPT_NODE:
        return fn(val) if isinstance(val, ExprNode) else None
    if kind == _KIND_NODE_TUPLE:
        assert isinstance(val, tuple)
        return tuple(fn(x) for x in val)
    if kind == _KIND_NAMED_PAIRS:
        assert isinstance(val, tuple)
        return tuple((k, fn(v)) for k, v in val)
    if kind == _KIND_NODE_PAIRS:
        assert isinstance(val, tuple)
        return tuple((fn(a), fn(b)) for a, b in val)
    assert isinstance(val, tuple)
    return tuple(replace(spec, expr=fn(spec.expr.to_expr_node())) for spec in val)


def _make_children_fn(specs: tuple[tuple[str, int, _FieldGetter], ...]) -> _ChildrenFn:
    if not specs:
        return _empty_children
    if len(specs) == 1 and specs[0][1] == _KIND_NODE_TUPLE:
        getter = specs[0][2]

        def _get_tuple(node: ExprNode) -> tuple[ExprNode, ...]:
            val = getter(node)
            assert isinstance(val, tuple)
            return val

        return _get_tuple
    if all(kind == _KIND_NODE for _, kind, _ in specs):
        if len(specs) == 1:
            getter = specs[0][2]

            def _get_one(node: ExprNode) -> tuple[ExprNode, ...]:
                val = getter(node)
                assert isinstance(val, ExprNode)
                return (val,)

            return _get_one
        multi_get = attrgetter(*(name for name, _, _ in specs))

        def _get_multi(node: ExprNode) -> tuple[ExprNode, ...]:
            return multi_get(node)

        return _get_multi

    def _get_general(node: ExprNode) -> tuple[ExprNode, ...]:
        out: list[ExprNode] = []
        for _, kind, getter in specs:
            _append_field_children(kind, getter(node), out)
        return tuple(out)

    return _get_general


def _make_map_fn(specs: tuple[tuple[str, int, _FieldGetter], ...]) -> _MapChildrenFn:
    if not specs:
        return _identity_map
    if len(specs) == 1 and specs[0][1] == _KIND_NODE:
        name, _, getter = specs[0]

        def _map_one(node: ExprNode, fn: Callable[[ExprNode], ExprNode]) -> ExprNode:
            val = getter(node)
            assert isinstance(val, ExprNode)
            return replace(node, **{name: fn(val)})

        return _map_one

    def _map_general(node: ExprNode, fn: Callable[[ExprNode], ExprNode]) -> ExprNode:
        updates = {name: _map_field_value(kind, getter(node), fn) for name, kind, getter in specs}
        return replace(node, **updates)

    return _map_general


def _build_node_traversal(cls: type[ExprNode]) -> None:
    hints = get_type_hints(cls)
    specs = tuple(
        (f.name, kind, attrgetter(f.name))
        for f in fields(cls)
        if (kind := _FIELD_HINT_KINDS.get(hints.get(f.name))) is not None
    )
    _CHILDREN_CACHE[cls] = _make_children_fn(specs)
    _MAP_CACHE[cls] = _make_map_fn(specs)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ColNode(ExprNode):
    table: str | None = None
    schema: str | None = None
    name: str
    pg_type: str | None = None
    is_system: bool = False

    def node_pg_type(self) -> str | None:
        return self.pg_type


def _freeze_lit_value(val: object) -> object:
    if isinstance(val, list):
        return tuple(_freeze_lit_value(item) for item in val)
    return val


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class LitNode(ExprNode):
    value: object
    pg_type: str | None = None
    is_null_lit: bool = False
    is_inline: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.value, list):
            object.__setattr__(self, "value", _freeze_lit_value(self.value))

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ParamNode(ExprNode):
    name: str
    pg_type: str
    binder: object = None

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class UnaryOpNode(ExprNode):
    op: str  # "-" | "NOT"
    operand: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class BinaryOpNode(ExprNode):
    op: str
    left: ExprNode
    right: ExprNode
    op_schema: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class BoolCombineNode(ExprNode):
    op: str  # "AND" | "OR"
    items: tuple[ExprNode, ...]


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class CompareNode(ExprNode):
    op: str  # "=" | "<>" | "<" | "<=" | ">" | ">="
    left: ExprNode
    right: ExprNode
    op_schema: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class InAnyNode(ExprNode):
    left: ExprNode
    right: ExprNode
    negated: bool = False
    op_schema: str | None = None
    item_op_schemas: tuple[str | None, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class BetweenNode(ExprNode):
    expr: ExprNode
    low: ExprNode
    high: ExprNode
    negated: bool = False
    op_schema: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class LikeNode(ExprNode):
    expr: ExprNode
    pattern: ExprNode
    ilike: bool = False
    negated: bool = False
    escape: ExprNode | None = None
    op_schema: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class IsNullNode(ExprNode):
    expr: ExprNode
    negated: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class IsBoolNode(ExprNode):
    expr: ExprNode
    value: bool
    negated: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class IsDistinctNode(ExprNode):
    left: ExprNode
    right: ExprNode
    negated: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class SubscriptNode(ExprNode):
    expr: ExprNode
    index: ExprNode | None = None
    upper: ExprNode | None = None
    is_slice: bool = False
    pg_type: str | None = None

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class FilterNode(ExprNode):
    agg: ExprNode
    predicate: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class WindowNode(ExprNode):
    expr: ExprNode
    partition_by: tuple[ExprNode, ...] = ()
    order_by: tuple[OrderSpec, ...] = ()
    frame: WindowFrame | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class CastNode(ExprNode):
    expr: ExprNode
    pg_type: str

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ExtractNode(ExprNode):
    field: ExtractField
    expr: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class CaseNode(ExprNode):
    whens: tuple[tuple[ExprNode, ExprNode], ...]
    else_expr: ExprNode | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class TupleNode(ExprNode):
    items: tuple[ExprNode, ...]


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class CollateNode(ExprNode):
    expr: ExprNode
    collation: str


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class AtTimeZoneNode(ExprNode):
    expr: ExprNode
    tz: ExprNode


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ExcludedNode(ExprNode):
    name: str
    pg_type: str | None = None

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class OldNewNode(ExprNode):
    qualifier: str
    name: str
    pg_type: str | None = None

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class CurrvalNode(ExprNode):
    schema: str | None
    table: str
    column: str


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class SubqueryNode(ExprNode):
    payload: object
    pg_type: str | None = None
    policy_sql: str | None = None
    policy_checks: tuple[PolicySubqueryCheck, ...] = ()

    def node_pg_type(self) -> str | None:
        return self.pg_type


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ExistsNode(ExprNode):
    payload: object
    negated: bool = False
    policy_sql: str | None = None
    policy_checks: tuple[PolicySubqueryCheck, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class InSubqueryNode(ExprNode):
    left: ExprNode
    payload: object
    negated: bool = False
    policy_sql: str | None = None
    policy_checks: tuple[PolicySubqueryCheck, ...] = ()
