"""Single-source SQL operator table (`OP_SPECS`), precedence (`Prec`), and receiver checks."""

from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol

from pgdorm.model._expr._ast import ColNode, ExprNode
from pgdorm.model._expr._builtins import JSON_SQL_ALTERNATIVE_HINT
from pgdorm.model._expr._errors import QueryBuildError
from pgdorm.model._expr._pg_values import is_forbidden_json_pg_type
from pgdorm.model._expr._types import is_range_pg_type


class Prec(IntEnum):
    """Canonical PostgreSQL operator precedence levels shared by DDL and DML renderers."""

    NONE = 0
    OR = 10
    AND = 20
    NOT = 30
    IS = 40
    BETWEEN_LIKE = 45
    COMPARE = 50
    OTHER = 60
    AT_TIME_ZONE = 65
    ADD = 70
    MUL = 80
    EXP = 85
    COLLATE = 90
    SUBSCRIPT = 95
    ATOM = 100


class _HasExprMeta(Protocol):
    @property
    def _pg_type(self) -> str | None: ...
    def _as_expr_node(self) -> ExprNode: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class OpSpec:
    """Single-source declaration of a typed SQL expression operator."""

    sql: str
    prec: Prec
    receivers: frozenset[str] = frozenset()
    receiver_kinds: frozenset[str] = frozenset()
    operand: str | None = None
    returns: str | None = None
    reject_null: bool = False
    binop: bool = False
    assoc: bool = False
    non_assoc: bool = False
    label: str = ""
    expected_desc: str = ""


_STR_RECEIVERS: frozenset[str] = frozenset(
    {"text", "varchar", "char", "bpchar", "citext", "custom:citext", "name"}
)
_STR_PREFIXES: tuple[str, ...] = ("varchar(", "char(", "character(", "character varying(")
_KIND_STR: frozenset[str] = frozenset({"str"})
_KIND_ARR: frozenset[str] = frozenset({"array"})
_KIND_ARR_RANGE: frozenset[str] = frozenset({"array", "range", "multirange"})
_KIND_STR_ARR_RANGE: frozenset[str] = frozenset({"str", "array", "range", "multirange"})
_LTREE_RECEIVERS: frozenset[str] = frozenset({"ltree", "custom:ltree"})
_INET_RECEIVERS: frozenset[str] = frozenset({"inet", "cidr"})
_TS_RECEIVERS: frozenset[str] = frozenset({"timestamp", "timestamptz", "time", "timetz"})
_BOX_RECEIVERS: frozenset[str] = frozenset({"box", "custom:box"})
_GEOM_RECEIVERS: frozenset[str] = frozenset({"point", "custom:point", "box", "custom:box"})
_BOOL_RECEIVERS: frozenset[str] = frozenset({"bool", "boolean"})
_TSVECTOR_RECEIVERS: frozenset[str] = frozenset({"tsvector", "custom:tsvector"})


def is_string_pg_type(pg_type: str | None) -> bool:
    """Return True if `pg_type` denotes a PostgreSQL string/text column type."""
    if pg_type is None or pg_type.endswith("[]"):
        return False
    if pg_type in _STR_RECEIVERS:
        return True
    norm = pg_type.removeprefix("custom:").lower()
    return norm in _STR_RECEIVERS or norm.startswith(_STR_PREFIXES)


def _matches_receiver_kind(pg_type: str, kinds: frozenset[str]) -> bool:
    if "array" in kinds and pg_type.endswith("[]"):
        return True
    if "str" in kinds and is_string_pg_type(pg_type):
        return True
    if "range" in kinds and is_range_pg_type(pg_type):
        return True
    return "multirange" in kinds and pg_type.endswith("multirange")


def check_receiver(expr: _HasExprMeta, spec: OpSpec) -> None:
    """Validate `expr._pg_type` against `spec` at expression-build time (skips when `None`)."""
    pg_type = expr._pg_type
    if pg_type is None or pg_type in spec.receivers:
        return
    if spec.receiver_kinds and _matches_receiver_kind(pg_type, spec.receiver_kinds):
        return
    if is_forbidden_json_pg_type(pg_type):
        raise QueryBuildError(
            f"{spec.label}() is forbidden on JSON/JSONB columns. {JSON_SQL_ALTERNATIVE_HINT}"
        )
    node = expr._as_expr_node()
    target = f"column {node.name!r}" if isinstance(node, ColNode) else "expression"
    raise QueryBuildError(
        f"{spec.label}() is not valid on {target} of PostgreSQL type {pg_type!r}; "
        f"expected {spec.expected_desc}."
    )


def check_op_receiver(expr: _HasExprMeta, op_name: str) -> None:
    """Validate `expr._pg_type` against `OP_SPECS[op_name]`."""
    check_receiver(expr, OP_SPECS[op_name])


def _str_pred(
    name: str, sql: str, prec: Prec, *, reject_null: bool = True, binop: bool = False
) -> tuple[str, OpSpec]:
    return (
        name,
        OpSpec(
            sql=sql,
            prec=prec,
            receivers=_STR_RECEIVERS,
            receiver_kinds=_KIND_STR,
            operand="text",
            returns="bool",
            reject_null=reject_null,
            binop=binop,
            label=name,
            expected_desc="a text/string type",
        ),
    )


def _ltree_op(name: str, sql: str, operand: str, returns: str) -> tuple[str, OpSpec]:
    return (
        name,
        OpSpec(
            sql=sql,
            prec=Prec.OTHER,
            receivers=_LTREE_RECEIVERS,
            operand=operand,
            returns=returns,
            binop=True,
            label=name,
            expected_desc="ltree",
        ),
    )


def _inet_op(name: str, sql: str, operand: str) -> tuple[str, OpSpec]:
    return (
        name,
        OpSpec(
            sql=sql,
            prec=Prec.OTHER,
            receivers=_INET_RECEIVERS,
            operand=operand,
            returns="bool",
            binop=True,
            label=name,
            expected_desc="inet or cidr",
        ),
    )


def _bool_check(name: str, sql: str) -> tuple[str, OpSpec]:
    return (
        name,
        OpSpec(
            sql=sql,
            prec=Prec.IS,
            receivers=_BOOL_RECEIVERS,
            returns="bool",
            label=name,
            expected_desc="bool",
        ),
    )


def _arr_op(name: str, sql: str, prec: Prec = Prec.ATOM) -> tuple[str, OpSpec]:
    return (
        name,
        OpSpec(
            sql=sql,
            prec=prec,
            receiver_kinds=_KIND_ARR,
            label=name,
            expected_desc="an array type",
        ),
    )


OP_SPECS: dict[str, OpSpec] = dict(
    (
        # Boolean predicates
        _bool_check("is_true", "IS TRUE"),
        _bool_check("is_not_true", "IS NOT TRUE"),
        _bool_check("is_false", "IS FALSE"),
        _bool_check("is_not_false", "IS NOT FALSE"),
        # Pattern & text operators
        _str_pred("like", "LIKE", Prec.BETWEEN_LIKE),
        _str_pred("not_like", "NOT LIKE", Prec.BETWEEN_LIKE),
        _str_pred("ilike", "ILIKE", Prec.BETWEEN_LIKE),
        _str_pred("not_ilike", "NOT ILIKE", Prec.BETWEEN_LIKE),
        _str_pred("startswith", "LIKE", Prec.BETWEEN_LIKE),
        _str_pred("endswith", "LIKE", Prec.BETWEEN_LIKE),
        _str_pred("like_template", "LIKE", Prec.BETWEEN_LIKE),
        _str_pred("ilike_template", "ILIKE", Prec.BETWEEN_LIKE),
        _str_pred("regex", "~", Prec.OTHER, binop=True),
        _str_pred("not_regex", "!~", Prec.OTHER, binop=True),
        _str_pred("iregex", "~*", Prec.OTHER, binop=True),
        _str_pred("not_iregex", "!~*", Prec.OTHER, binop=True),
        (
            "concat",
            OpSpec(
                sql="||",
                prec=Prec.OTHER,
                receivers=_STR_RECEIVERS,
                receiver_kinds=_KIND_STR,
                operand="text",
                returns="text",
                binop=True,
                assoc=True,
                label="concat",
                expected_desc="a text/string type",
            ),
        ),
        (
            "collate",
            OpSpec(
                sql="COLLATE",
                prec=Prec.COLLATE,
                receivers=_STR_RECEIVERS,
                receiver_kinds=_KIND_STR,
                label="collate",
                expected_desc="a text/string type",
            ),
        ),
        # Temporal timezone conversion
        (
            "at_time_zone",
            OpSpec(
                sql="AT TIME ZONE",
                prec=Prec.AT_TIME_ZONE,
                receivers=_TS_RECEIVERS,
                operand="text",
                label="at_time_zone",
                expected_desc="timestamp, timestamptz, or time",
            ),
        ),
        # Containment & overlap
        (
            "contains",
            OpSpec(
                sql="@>",
                prec=Prec.OTHER,
                receivers=_STR_RECEIVERS | _BOX_RECEIVERS,
                receiver_kinds=_KIND_STR_ARR_RANGE,
                returns="bool",
                reject_null=True,
                binop=True,
                label="contains",
                expected_desc="text, array, range, multirange, or box",
            ),
        ),
        (
            "contained_by",
            OpSpec(
                sql="<@",
                prec=Prec.OTHER,
                receivers=_GEOM_RECEIVERS,
                receiver_kinds=_KIND_ARR_RANGE,
                returns="bool",
                reject_null=True,
                binop=True,
                label="contained_by",
                expected_desc="array, range, multirange, point, or box",
            ),
        ),
        (
            "overlaps",
            OpSpec(
                sql="&&",
                prec=Prec.OTHER,
                receivers=_BOX_RECEIVERS,
                receiver_kinds=_KIND_ARR_RANGE,
                returns="bool",
                reject_null=True,
                binop=True,
                label="overlaps",
                expected_desc="array, range, multirange, or box",
            ),
        ),
        # Full-text search
        (
            "ts_match",
            OpSpec(
                sql="@@",
                prec=Prec.OTHER,
                receivers=_TSVECTOR_RECEIVERS,
                operand="tsquery",
                returns="bool",
                binop=True,
                label="ts_match",
                expected_desc="tsvector",
            ),
        ),
        # ltree
        _ltree_op("ltree_ancestor_of", "@>", "custom:ltree", "bool"),
        _ltree_op("ltree_descendant_of", "<@", "custom:ltree", "bool"),
        _ltree_op("ltree_match", "~", "custom:lquery", "bool"),
        _ltree_op("ltree_concat", "||", "custom:ltree", "custom:ltree"),
        # inet / cidr
        _inet_op("inet_contained_by", "<<", "cidr"),
        _inet_op("inet_contained_by_or_eq", "<<=", "cidr"),
        _inet_op("inet_contains", ">>", "inet"),
        _inet_op("inet_contains_or_eq", ">>=", "inet"),
        # Array operations
        _arr_op("array_append", "array_append"),
        _arr_op("array_prepend", "array_prepend"),
        _arr_op("array_cat", "array_cat"),
        _arr_op("array_remove", "array_remove"),
        _arr_op("array_replace", "array_replace"),
        _arr_op("array_get", "[]", Prec.SUBSCRIPT),
        _arr_op("array_slice", "[:]", Prec.SUBSCRIPT),
        # Null, distinctness, range membership, and unary operators
        ("is_null", OpSpec(sql="IS NULL", prec=Prec.IS, returns="bool", label="is_null")),
        (
            "is_not_null",
            OpSpec(sql="IS NOT NULL", prec=Prec.IS, returns="bool", label="is_not_null"),
        ),
        (
            "is_distinct_from",
            OpSpec(sql="IS DISTINCT FROM", prec=Prec.IS, returns="bool", label="is_distinct_from"),
        ),
        (
            "is_not_distinct_from",
            OpSpec(
                sql="IS NOT DISTINCT FROM",
                prec=Prec.IS,
                returns="bool",
                label="is_not_distinct_from",
            ),
        ),
        (
            "between",
            OpSpec(sql="BETWEEN", prec=Prec.BETWEEN_LIKE, returns="bool", label="between"),
        ),
        (
            "not_between",
            OpSpec(sql="NOT BETWEEN", prec=Prec.BETWEEN_LIKE, returns="bool", label="not_between"),
        ),
        ("in_any", OpSpec(sql="= ANY", prec=Prec.COMPARE, returns="bool", label="in_any")),
        ("ne_all", OpSpec(sql="<> ALL", prec=Prec.COMPARE, returns="bool", label="ne_all")),
        ("not", OpSpec(sql="NOT", prec=Prec.NOT, returns="bool", label="~")),
        ("neg", OpSpec(sql="-", prec=Prec.MUL, label="-")),
        ("floordiv", OpSpec(sql="floor", prec=Prec.ATOM, label="//")),
        # Core SQL boolean, comparison, and arithmetic operators
        ("or", OpSpec(sql="OR", prec=Prec.OR, binop=True, assoc=True, label="or")),
        ("and", OpSpec(sql="AND", prec=Prec.AND, binop=True, assoc=True, label="and")),
        ("eq", OpSpec(sql="=", prec=Prec.COMPARE, binop=True, non_assoc=True, label="==")),
        ("ne", OpSpec(sql="<>", prec=Prec.COMPARE, binop=True, non_assoc=True, label="!=")),
        ("ne_bang", OpSpec(sql="!=", prec=Prec.COMPARE, binop=True, non_assoc=True, label="!=")),
        ("lt", OpSpec(sql="<", prec=Prec.COMPARE, binop=True, non_assoc=True, label="<")),
        ("le", OpSpec(sql="<=", prec=Prec.COMPARE, binop=True, non_assoc=True, label="<=")),
        ("gt", OpSpec(sql=">", prec=Prec.COMPARE, binop=True, non_assoc=True, label=">")),
        ("ge", OpSpec(sql=">=", prec=Prec.COMPARE, binop=True, non_assoc=True, label=">=")),
        ("add", OpSpec(sql="+", prec=Prec.ADD, binop=True, assoc=True, label="+")),
        ("sub", OpSpec(sql="-", prec=Prec.ADD, binop=True, label="-")),
        ("mul", OpSpec(sql="*", prec=Prec.MUL, binop=True, assoc=True, label="*")),
        ("div", OpSpec(sql="/", prec=Prec.MUL, binop=True, label="/")),
        ("mod", OpSpec(sql="%", prec=Prec.MUL, binop=True, label="%")),
        ("exp", OpSpec(sql="^", prec=Prec.EXP, binop=True, label="^")),
    )
)

BINOP_PREC: dict[str, int] = {spec.sql: int(spec.prec) for spec in OP_SPECS.values() if spec.binop}

ASSOC_BINOPS: frozenset[str] = frozenset(
    spec.sql
    for spec in OP_SPECS.values()
    if spec.binop and spec.assoc and spec.prec in (Prec.OTHER, Prec.ADD, Prec.MUL)
)

NON_ASSOC_BINOPS: frozenset[str] = frozenset(
    spec.sql for spec in OP_SPECS.values() if spec.binop and spec.non_assoc
)

__all__ = [
    "ASSOC_BINOPS",
    "BINOP_PREC",
    "NON_ASSOC_BINOPS",
    "OP_SPECS",
    "OpSpec",
    "Prec",
    "check_op_receiver",
    "check_receiver",
    "is_string_pg_type",
]
