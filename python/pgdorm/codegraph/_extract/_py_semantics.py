"""Pure-stdlib Python 3.15 semantic analysis: complexity, typing, descriptors, entrypoints."""

import ast

from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge, ProvenanceKind

__all__ = [
    "classify_type_only_imports",
    "compute_cognitive_complexity",
    "compute_param_count",
    "detect_entrypoint",
    "extract_annotation_refs",
    "has_property_decorator",
    "import_locals_from_stmts",
    "is_type_checking_guard",
]

_HTTP_METHODS: frozenset[str] = frozenset({"get", "post", "put", "delete", "patch"})
_CLI_DECORATORS: frozenset[str] = frozenset({"command", "default"})
_PROPERTY_DECORATORS: frozenset[str] = frozenset({"property", "cached_property"})
_NESTING_STMTS = (
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Match,
)


def _attr_dotted(node: ast.expr) -> str | None:
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _resolve_dotted(dotted: str, aliases: dict[str, str]) -> str:
    head, sep, tail = dotted.partition(".")
    mapped = aliases.get(head)
    if mapped is None:
        return dotted
    return f"{mapped}{sep}{tail}" if sep else mapped


def compute_param_count(args: ast.arguments, *, is_method: bool = False) -> int:
    """Count non-`self`/`cls` parameters of a Python function or method."""
    positional = [*args.posonlyargs, *args.args]
    total = len(positional) + len(args.kwonlyargs)
    if args.vararg is not None:
        total += 1
    if args.kwarg is not None:
        total += 1
    if is_method and positional and positional[0].arg in ("self", "cls"):
        total -= 1
    return total


def _expr_complexity(node: ast.AST | None, nesting: int) -> int:
    if node is None:
        return 0
    if isinstance(node, ast.Lambda):
        return _expr_complexity(node.body, nesting + 1)
    if isinstance(node, ast.IfExp):
        return (
            1
            + nesting
            + _expr_complexity(node.test, nesting)
            + _expr_complexity(node.body, nesting)
            + _expr_complexity(node.orelse, nesting)
        )
    if isinstance(node, ast.BoolOp):
        return 1 + sum(_expr_complexity(v, nesting) for v in node.values)
    return sum(_expr_complexity(child, nesting) for child in ast.iter_child_nodes(node))


def _if_complexity(stmt: ast.If, nesting: int) -> int:
    score = 1 + nesting + _expr_complexity(stmt.test, nesting)
    score += _stmts_complexity(stmt.body, nesting + 1)
    orelse = stmt.orelse
    while len(orelse) == 1 and isinstance(orelse[0], ast.If):
        elif_stmt = orelse[0]
        score += 1 + _expr_complexity(elif_stmt.test, nesting)
        score += _stmts_complexity(elif_stmt.body, nesting + 1)
        orelse = elif_stmt.orelse
    if orelse:
        score += 1 + _stmts_complexity(orelse, nesting + 1)
    return score


def _try_complexity(stmt: ast.Try | ast.TryStar, nesting: int) -> int:
    score = _stmts_complexity(stmt.body, nesting)
    score += sum(1 + nesting + _stmts_complexity(h.body, nesting + 1) for h in stmt.handlers)
    if stmt.orelse:
        score += 1 + _stmts_complexity(stmt.orelse, nesting + 1)
    return score + _stmts_complexity(stmt.finalbody, nesting)


def _nested_block_complexity(stmt: ast.stmt, nesting: int) -> int:
    score = 1 + nesting
    if isinstance(stmt, (ast.For, ast.AsyncFor)):
        score += _expr_complexity(stmt.iter, nesting) + _stmts_complexity(stmt.body, nesting + 1)
        return score + (1 + _stmts_complexity(stmt.orelse, nesting + 1) if stmt.orelse else 0)
    if isinstance(stmt, ast.While):
        score += _expr_complexity(stmt.test, nesting) + _stmts_complexity(stmt.body, nesting + 1)
        return score + (1 + _stmts_complexity(stmt.orelse, nesting + 1) if stmt.orelse else 0)
    assert isinstance(stmt, ast.Match)
    return score + sum(_stmts_complexity(c.body, nesting + 1) for c in stmt.cases)


def _stmts_complexity(stmts: list[ast.stmt], nesting: int) -> int:
    score = 0
    for stmt in stmts:
        if isinstance(stmt, ast.If):
            score += _if_complexity(stmt, nesting)
        elif isinstance(stmt, (ast.Try, ast.TryStar)):
            score += _try_complexity(stmt, nesting)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            score += sum(_expr_complexity(item.context_expr, nesting) for item in stmt.items)
            score += _stmts_complexity(stmt.body, nesting)
        elif isinstance(stmt, _NESTING_STMTS):
            score += _nested_block_complexity(stmt, nesting)
        elif isinstance(stmt, (ast.Return, ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr)):
            score += _expr_complexity(stmt.value, nesting)
    return score


def compute_cognitive_complexity(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Compute a static cognitive complexity score for a Python function or method."""
    return _stmts_complexity(node.body, 0)


def _decorator_dotted(dec: ast.expr) -> tuple[str | None, ast.Call | None]:
    if isinstance(dec, ast.Call):
        return _attr_dotted(dec.func), dec
    return _attr_dotted(dec), None


def has_property_decorator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return True when a method carries `@property` or `@cached_property`."""
    for dec in node.decorator_list:
        dotted, _ = _decorator_dotted(dec)
        if dotted is None:
            continue
        leaf = dotted.rsplit(".", maxsplit=1)[-1]
        if leaf in _PROPERTY_DECORATORS:
            return True
    return False


def _first_str_arg(call: ast.Call | None, *, kw_name: str = "path") -> str:
    if call is None:
        return ""
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value
    for kw in call.keywords:
        if (
            kw.arg == kw_name
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return kw.value.value
    return ""


def detect_entrypoint(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    aliases: dict[str, str],
) -> tuple[str, str] | None:
    """Classify route, CLI command, pytest fixture, or test function entrypoints."""
    for dec in node.decorator_list:
        dotted, call = _decorator_dotted(dec)
        if dotted is None:
            continue
        resolved = _resolve_dotted(dotted, aliases)
        leaf = resolved.rsplit(".", maxsplit=1)[-1]
        if "." in dotted and leaf in _HTTP_METHODS:
            return "route", _first_str_arg(call, kw_name="path")
        if "." in dotted and leaf in _CLI_DECORATORS:
            return "cli", _first_str_arg(call, kw_name="name") or node.name
        if leaf == "fixture" and (resolved == "fixture" or "pytest" in resolved):
            return "fixture", node.name
    if node.name.startswith("test_"):
        return "test", node.name
    return None


def _collect_annotation_exprs(tree: ast.Module) -> set[int]:
    ann_node_ids: set[int] = set()
    for node in ast.walk(tree):
        roots: list[ast.expr] = []
        if isinstance(node, (ast.AnnAssign, ast.arg)) and node.annotation is not None:
            roots.append(node.annotation)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
            roots.append(node.returns)
        elif isinstance(node, ast.TypeAlias):
            roots.append(node.value)
        for root in roots:
            for sub in ast.walk(root):
                ann_node_ids.add(id(sub))
    return ann_node_ids


def is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _import_locals_from_stmt(stmt: ast.stmt) -> list[str]:
    if isinstance(stmt, ast.Import):
        return [alias.asname or alias.name.split(".")[0] for alias in stmt.names]
    if isinstance(stmt, ast.ImportFrom):
        return [alias.asname or alias.name for alias in stmt.names if alias.name != "*"]
    return []


def import_locals_from_stmts(stmts: list[ast.stmt]) -> set[str]:
    """Collect imported local names from top-level and `TYPE_CHECKING` statements."""
    found: set[str] = set()
    for stmt in stmts:
        found.update(_import_locals_from_stmt(stmt))
        if isinstance(stmt, ast.If) and is_type_checking_guard(stmt):
            found.update(import_locals_from_stmts(stmt.body))
    return found


def _names_in_type_checking_blocks(tree: ast.Module) -> set[str]:
    tc_locals: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.If) and is_type_checking_guard(stmt):
            tc_locals.update(import_locals_from_stmts(stmt.body))
    return tc_locals


def classify_type_only_imports(tree: ast.Module, imported_locals: set[str]) -> set[str]:
    """Return imported local names used exclusively in type annotations or `TYPE_CHECKING`."""
    if not imported_locals:
        return set()
    ann_ids = _collect_annotation_exprs(tree)
    ann_used: set[str] = set()
    runtime_used: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in imported_locals
        ):
            if id(node) in ann_ids:
                ann_used.add(node.id)
            else:
                runtime_used.add(node.id)
    tc_only = _names_in_type_checking_blocks(tree)
    return ((ann_used - runtime_used) | (tc_only - runtime_used)) & imported_locals


def extract_annotation_refs(
    expr: ast.expr | None,
    *,
    file_path: str,
    scope_key: str,
    aliases: dict[str, str],
    local_keys: dict[str, str],
    seen: set[str],
) -> list[ExtractedEdge]:
    """Extract `TYPE_RESOLVED` reference edges from a type annotation (including `Annotated`)."""
    if expr is None:
        return []
    edges: list[ExtractedEdge] = []
    for sub in ast.walk(expr):
        dotted: str | None = None
        line = 1
        if isinstance(sub, ast.Attribute):
            dotted = _attr_dotted(sub)
            line = sub.lineno
        elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            dotted = sub.id
            line = sub.lineno
        if dotted is None:
            continue
        head = dotted.split(".", maxsplit=1)[0]
        if head not in aliases and head not in local_keys:
            continue
        target_key = local_keys.get(dotted, f"py:{_resolve_dotted(dotted, aliases)}")
        if target_key == scope_key or target_key in seen:
            continue
        seen.add(target_key)
        edges.append(
            ExtractedEdge(
                file_path=file_path,
                source_key=scope_key,
                target_key=target_key,
                kind_id=EdgeKind.REFERENCES,
                provenance_id=ProvenanceKind.TYPE_RESOLVED,
                line=line,
                confidence=85,
            )
        )
    return edges
