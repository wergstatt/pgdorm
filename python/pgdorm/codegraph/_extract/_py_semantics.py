"""Python AST semantic helpers: cognitive complexity, entrypoints, and type annotations."""

import ast
from collections.abc import Mapping

_ROUTE_METHODS: frozenset[str] = frozenset(
    {"get", "post", "put", "patch", "delete", "options", "head", "route", "api_route", "websocket"}
)
_CLI_DECORATORS: frozenset[str] = frozenset({"command", "default"})


def _resolve_dotted(name: str, aliases: Mapping[str, str]) -> str:
    head, sep, tail = name.partition(".")
    if head in aliases:
        base = aliases[head]
        return f"{base}.{tail}" if sep else base
    return name


def _attr_dotted(node: ast.expr) -> str | None:
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return ".".join(parts)
    return None


def _first_str_arg(call: ast.Call | None) -> str:
    if call is None:
        return ""
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value
    for kw in call.keywords:
        if (
            kw.arg == "path"
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return kw.value.value
    return ""


def has_property_decorator(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        dotted = _attr_dotted(target)
        if dotted is not None and dotted.rsplit(".", maxsplit=1)[-1] == "property":
            return True
    return False


def _fixture_name_arg(call: ast.Call | None) -> str:
    if call is None:
        return ""
    for kw in call.keywords:
        if (
            kw.arg == "name"
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return kw.value.value
    return ""


def _classify_decorator(dec: ast.expr, aliases: Mapping[str, str]) -> tuple[str, str] | None:
    call = dec if isinstance(dec, ast.Call) else None
    target = dec.func if isinstance(dec, ast.Call) else dec
    dotted = _attr_dotted(target)
    if dotted is None:
        return None
    resolved = _resolve_dotted(dotted, aliases)
    last = resolved.rsplit(".", maxsplit=1)[-1]
    if last in _ROUTE_METHODS and "." in dotted:
        return ("route", _first_str_arg(call))
    if last in _CLI_DECORATORS and "." in dotted:
        return ("cli", "")
    if last == "fixture" and (dotted == "fixture" or resolved.startswith("pytest.")):
        return ("fixture", _fixture_name_arg(call))
    return None


def detect_entrypoint(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    aliases: Mapping[str, str],
) -> tuple[str, str] | None:
    for dec in fn.decorator_list:
        hit = _classify_decorator(dec, aliases)
        if hit is not None:
            return hit
    if fn.name.startswith("test_"):
        return ("test", "")
    return None


def count_params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    args = fn.args
    positional = [*args.posonlyargs, *args.args]
    if positional and positional[0].arg in ("self", "cls"):
        positional = positional[1:]
    total = len(positional) + len(args.kwonlyargs)
    if args.vararg is not None:
        total += 1
    if args.kwarg is not None:
        total += 1
    return total


def _expr_complexity(expr: ast.expr | None, nesting: int) -> int:
    if expr is None:
        return 0
    if isinstance(expr, ast.BoolOp):
        return 1 + sum(_expr_complexity(val, nesting) for val in expr.values)
    if isinstance(expr, ast.IfExp):
        return (
            1
            + nesting
            + _expr_complexity(expr.test, nesting)
            + _expr_complexity(expr.body, nesting + 1)
            + _expr_complexity(expr.orelse, nesting + 1)
        )
    if isinstance(expr, ast.Lambda):
        return _expr_complexity(expr.body, nesting + 1)
    return _children_expr_complexity(expr, nesting)


def _children_expr_complexity(expr: ast.expr, nesting: int) -> int:
    score = 0
    for child in ast.iter_child_nodes(expr):
        if isinstance(child, ast.expr):
            score += _expr_complexity(child, nesting)
        elif isinstance(child, ast.comprehension):
            score += _expr_complexity(child.iter, nesting)
            score += sum(_expr_complexity(cond, nesting) for cond in child.ifs)
    return score


def _if_complexity(stmt: ast.If, nesting: int, *, is_elif: bool = False) -> int:
    score = (1 if is_elif else 1 + nesting) + _expr_complexity(stmt.test, nesting)
    score += _stmts_complexity(stmt.body, nesting + 1)
    if len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If):
        score += _if_complexity(stmt.orelse[0], nesting, is_elif=True)
    elif stmt.orelse:
        score += 1 + _stmts_complexity(stmt.orelse, nesting + 1)
    return score


def _try_complexity(stmt: ast.Try | ast.TryStar, nesting: int) -> int:
    score = _stmts_complexity(stmt.body, nesting)
    for handler in stmt.handlers:
        score += 1 + nesting + _stmts_complexity(handler.body, nesting + 1)
    if stmt.orelse:
        score += 1 + _stmts_complexity(stmt.orelse, nesting + 1)
    if stmt.finalbody:
        score += _stmts_complexity(stmt.finalbody, nesting)
    return score


def _loop_complexity(stmt: ast.For | ast.AsyncFor | ast.While, nesting: int) -> int:
    head = stmt.test if isinstance(stmt, ast.While) else stmt.iter
    score = 1 + nesting + _expr_complexity(head, nesting)
    score += _stmts_complexity(stmt.body, nesting + 1)
    if stmt.orelse:
        score += 1 + _stmts_complexity(stmt.orelse, nesting + 1)
    return score


def _match_complexity(stmt: ast.Match, nesting: int) -> int:
    score = 1 + nesting + _expr_complexity(stmt.subject, nesting)
    for case in stmt.cases:
        score += _expr_complexity(case.guard, nesting + 1)
        score += _stmts_complexity(case.body, nesting + 1)
    return score


def _stmt_complexity(stmt: ast.stmt, nesting: int) -> int:
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        score = 0
    elif isinstance(stmt, ast.If):
        score = _if_complexity(stmt, nesting)
    elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        score = _loop_complexity(stmt, nesting)
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        score = sum(_expr_complexity(i.context_expr, nesting) for i in stmt.items) + (
            _stmts_complexity(stmt.body, nesting)
        )
    elif isinstance(stmt, (ast.Try, ast.TryStar)):
        score = _try_complexity(stmt, nesting)
    elif isinstance(stmt, ast.Match):
        score = _match_complexity(stmt, nesting)
    else:
        score = sum(
            _expr_complexity(child, nesting)
            for child in ast.iter_child_nodes(stmt)
            if isinstance(child, ast.expr)
        )
    return score


def _stmts_complexity(stmts: list[ast.stmt], nesting: int) -> int:
    return sum(_stmt_complexity(s, nesting) for s in stmts)


def compute_cognitive_complexity(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    return _stmts_complexity(fn.body, 0)


def collect_annotation_names(node: ast.expr | None) -> list[tuple[str, int]]:
    if node is None:
        return []
    found: list[tuple[str, int]] = []
    _walk_annotation(node, found)
    return found


def _walk_annotation(node: ast.expr, out: list[tuple[str, int]]) -> None:
    if isinstance(node, ast.Name):
        out.append((node.id, node.lineno))
    elif isinstance(node, ast.Attribute):
        dotted = _attr_dotted(node)
        if dotted is not None:
            out.append((dotted, node.lineno))
    elif isinstance(node, ast.Subscript):
        _walk_annotation(node.value, out)
        _walk_annotation(node.slice, out)
    elif isinstance(node, ast.BinOp):
        _walk_annotation(node.left, out)
        _walk_annotation(node.right, out)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            _walk_annotation(elt, out)


def _add_ann_roots(node: ast.expr | None, roots: set[str]) -> None:
    for dotted, _ in collect_annotation_names(node):
        roots.add(dotted.split(".", maxsplit=1)[0])


def _fn_ann_nodes(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.expr | None]:
    nodes: list[ast.expr | None] = [fn.returns]
    for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs):
        nodes.append(arg.annotation)
    if fn.args.vararg is not None:
        nodes.append(fn.args.vararg.annotation)
    if fn.args.kwarg is not None:
        nodes.append(fn.args.kwarg.annotation)
    return nodes


def collect_annotation_roots(tree: ast.Module) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.TypeAlias):
            _add_ann_roots(node.value, roots)
        elif isinstance(node, ast.AnnAssign):
            _add_ann_roots(node.annotation, roots)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for ann in _fn_ann_nodes(node):
                _add_ann_roots(ann, roots)
    return roots


def collect_runtime_name_roots(tree: ast.Module) -> set[str]:
    roots: set[str] = set()
    for stmt in tree.body:
        if not _is_type_checking_if(stmt):
            _collect_runtime_stmt(stmt, roots)
    return roots


def _is_type_checking_if(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.If):
        return False
    return _attr_dotted(stmt.test) in ("TYPE_CHECKING", "typing.TYPE_CHECKING")


def _collect_runtime_fn(stmt: ast.FunctionDef | ast.AsyncFunctionDef, roots: set[str]) -> None:
    for expr in (*stmt.decorator_list, *stmt.args.defaults, *stmt.args.kw_defaults):
        _collect_runtime_expr(expr, roots)
    for body_stmt in stmt.body:
        _collect_runtime_stmt(body_stmt, roots)


def _collect_runtime_cls(stmt: ast.ClassDef, roots: set[str]) -> None:
    for expr in (*stmt.decorator_list, *stmt.bases, *(kw.value for kw in stmt.keywords)):
        _collect_runtime_expr(expr, roots)
    for body_stmt in stmt.body:
        _collect_runtime_stmt(body_stmt, roots)


def _collect_runtime_stmt(stmt: ast.stmt, roots: set[str]) -> None:
    if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.TypeAlias)):
        return
    if isinstance(stmt, ast.AnnAssign):
        _collect_runtime_expr(stmt.value, roots)
        return
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        _collect_runtime_fn(stmt, roots)
        return
    if isinstance(stmt, ast.ClassDef):
        _collect_runtime_cls(stmt, roots)
        return
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, ast.stmt):
            _collect_runtime_stmt(child, roots)
        elif isinstance(child, ast.expr):
            _collect_runtime_expr(child, roots)


def _collect_runtime_expr(expr: ast.expr | None, roots: set[str]) -> None:
    if expr is None:
        return
    for node in ast.walk(expr):
        if isinstance(node, ast.Name):
            roots.add(node.id)


def _unwrap_union_none(node: ast.BinOp) -> ast.expr | None:
    if not isinstance(node.op, ast.BitOr):
        return None
    if isinstance(node.left, ast.Constant) and node.left.value is None:
        return node.right
    if isinstance(node.right, ast.Constant) and node.right.value is None:
        return node.left
    return None


def _unwrap_subscript_type(node: ast.Subscript) -> tuple[ast.expr, bool]:
    base_d = _attr_dotted(node.value)
    bname = base_d.rsplit(".", maxsplit=1)[-1] if base_d else ""
    if bname == "Optional":
        return node.slice, True
    if bname == "Annotated" and isinstance(node.slice, ast.Tuple) and node.slice.elts:
        return node.slice.elts[0], True
    return node.value, False


def unwrap_type_expr(ann: ast.expr) -> ast.expr:
    cur = ann
    while True:
        if isinstance(cur, ast.BinOp):
            if (unwrapped := _unwrap_union_none(cur)) is not None:
                cur = unwrapped
                continue
            return cur
        if isinstance(cur, ast.Subscript):
            cur, keep_going = _unwrap_subscript_type(cur)
            if keep_going:
                continue
            return cur
        return cur


def fn_metadata_and_kind(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    aliases: Mapping[str, str],
    *,
    is_method: bool,
) -> tuple[str, str, str, tuple[tuple[str, str | int | bool], ...]]:
    ep = detect_entrypoint(fn, aliases)
    meta: list[tuple[str, str | int | bool]] = []
    ep_kind, ep_detail = ep if ep is not None else ("", "")
    if ep is not None:
        kind_tag = "ENTRYPOINT"
        meta.append(("entrypoint_kind", ep_kind))
        if ep_detail and ep_kind == "route":
            meta.append(("route_path", ep_detail))
    else:
        kind_tag = "METHOD" if is_method else "FUNCTION"
    if is_method and has_property_decorator(fn):
        meta.append(("is_property", True))
    return kind_tag, ep_kind, ep_detail, tuple(meta)


def format_fn_sig(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(fn, ast.AsyncFunctionDef) else "def"
    ret = f" -> {ast.unparse(fn.returns)}" if fn.returns is not None else ""
    return f"{prefix} {fn.name}({ast.unparse(fn.args)}){ret}"


def format_class_sig(cls: ast.ClassDef) -> str:
    bases = ", ".join(ast.unparse(b) for b in cls.bases)
    return f"class {cls.name}({bases})" if bases else f"class {cls.name}"
