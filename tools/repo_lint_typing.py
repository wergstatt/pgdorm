"""Four-Wall typing-incentive lint rules and pure-AST public-`object` collector."""

import ast
import io
import re
import tokenize
from collections.abc import Sequence
from pathlib import Path

import griffe

from api_index import get_module, object_filepath, unwrap_alias
from repo_lint_ast import LintIssue, has_coverage_reason, has_typing_boundary_comment

_TY_IGNORE_BARE_RE = re.compile(r"#\s*ty:\s*ignore\b(?!\[)")
_TY_IGNORE_BRACKET_RE = re.compile(r"#\s*ty:\s*ignore\[")
_COVERAGE_PRAGMA_RE = re.compile(r"#\s*pragma:\s*no\s+cover\b")
_NEVER_NAMES: frozenset[str] = frozenset({"Never", "NoReturn"})

TY_IGNORE_BOUNDARY_THRESHOLD = 20

_PUBLIC_FACADE_SUFFIXES: tuple[str, ...] = (
    "",
    "enums",
    "typing",
    "model",
    "query",
    "runtime",
    "migrate",
    "migrate.enums",
    "testing",
)

# Python protocol dunders where PEP 484 / Liskov requires `object` parameters or returns.
_EXEMPT_DUNDERS: frozenset[str] = frozenset(
    {
        "__aexit__",
        "__bool__",
        "__class_getitem__",
        "__contains__",
        "__copy__",
        "__deepcopy__",
        "__delattr__",
        "__delete__",
        "__eq__",
        "__exit__",
        "__format__",
        "__get__",
        "__get_pydantic_core_schema__",
        "__get_pydantic_json_schema__",
        "__getattribute__",
        "__hash__",
        "__init_subclass__",
        "__len__",
        "__ne__",
        "__reduce__",
        "__reduce_ex__",
        "__repr__",
        "__set__",
        "__set_name__",
        "__setattr__",
        "__str__",
    }
)

# Covariant / existential containers where `Container[object]` means "any element type".
_EXISTENTIAL_CONTAINERS: frozenset[str] = frozenset(
    {
        "AbstractContextManager",
        "AsyncContextManager",
        "BoundQuery",
        "Channel",
        "Executable",
        "PipeHandle",
        "PreparedQuery",
        "ReadBoundQuery",
        "ReadPreparedQuery",
        "ReadQuery",
        "Returning",
        "Select",
        "SetOp",
        "TypeDecorator",
        "TypeForm",
    }
)

type _FnDef = ast.FunctionDef | ast.AsyncFunctionDef


def _check_ty_ignore_comment_token(
    tok_text: str,
    lineno: int,
    *,
    lines: Sequence[str],
    rel: str,
    out: list[LintIssue],
    require_pkg_boundary: bool,
) -> int:
    if _TY_IGNORE_BARE_RE.search(tok_text):
        out.append(
            LintIssue(
                rule="ty-ignore-bare",
                path=rel,
                line=lineno,
                message="bare `# ty: ignore` is forbidden; specify `# ty: ignore[rule]`",
            )
        )
        return 0
    if not _TY_IGNORE_BRACKET_RE.search(tok_text):
        return 0
    if rel.startswith("tools/"):
        out.append(
            LintIssue(
                rule="tools-no-ty-ignore",
                path=rel,
                line=lineno,
                message="`# ty: ignore[...]` is forbidden in tools/; fix the type directly",
            )
        )
        return 0
    if not rel.startswith("python/pgdorm/"):
        return 0
    if require_pkg_boundary and not has_typing_boundary_comment(lines, lineno):
        out.append(
            LintIssue(
                rule="typing-boundary-ty-ignore",
                path=rel,
                line=lineno,
                message=(
                    "`# ty: ignore[...]` in python/pgdorm/ requires `# typing-boundary: <reason>`"
                ),
            )
        )
    return 1


def check_ty_ignore_comments(
    text: str,
    lines: Sequence[str],
    rel: str,
    out: list[LintIssue],
    *,
    require_pkg_boundary: bool = False,
    skip_bench: bool = False,
) -> int:
    """Validate `# ty: ignore` hygiene and return the count of package `# ty: ignore[...]` lines."""
    if skip_bench or "ignore" not in text:
        return 0
    pkg_ignores = 0
    seen_lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type != tokenize.COMMENT or tok.start[0] in seen_lines:
            continue
        lineno = tok.start[0]
        seen_lines.add(lineno)
        pkg_ignores += _check_ty_ignore_comment_token(
            tok.string,
            lineno,
            lines=lines,
            rel=rel,
            out=out,
            require_pkg_boundary=require_pkg_boundary,
        )
    return pkg_ignores


def _count_file_ty_ignores(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    if "ignore" not in text:
        return 0
    seen: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT and _TY_IGNORE_BRACKET_RE.search(tok.string):
            seen.add(tok.start[0])
    return len(seen)


def count_ty_ignores(pkg_root: Path) -> int:
    """Count `# ty: ignore[...]` comment lines across `python/pgdorm/`."""
    return sum(_count_file_ty_ignores(p) for p in sorted(pkg_root.rglob("*.py")))


def check_coverage_pragmas(
    text: str,
    lines: Sequence[str],
    rel: str,
    out: list[LintIssue],
) -> int:
    """Require `# pragma: no cover  # <reason>` (or `# coverage-boundary:`) in `python/pgdorm/`."""
    if not rel.startswith("python/pgdorm/") or "pragma" not in text:
        return 0
    pragmas = 0
    seen_lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type != tokenize.COMMENT or tok.start[0] in seen_lines:
            continue
        if not _COVERAGE_PRAGMA_RE.search(tok.string):
            continue
        lineno = tok.start[0]
        seen_lines.add(lineno)
        if not has_coverage_reason(lines, lineno, tok.string):
            out.append(
                LintIssue(
                    rule="coverage-pragma-no-reason",
                    path=rel,
                    line=lineno,
                    message=(
                        "`# pragma: no cover` in python/pgdorm/ requires "
                        "`# pragma: no cover  # <reason>` (or preceding "
                        "`# coverage-boundary: <reason>`)"
                    ),
                )
            )
        pragmas += 1
    return pragmas


def _count_file_coverage_pragmas(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    if "pragma" not in text:
        return 0
    seen: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT and _COVERAGE_PRAGMA_RE.search(tok.string):
            seen.add(tok.start[0])
    return len(seen)


def count_coverage_pragmas(pkg_root: Path) -> int:
    """Count `# pragma: no cover` comment lines across `python/pgdorm/`."""
    return sum(_count_file_coverage_pragmas(p) for p in sorted(pkg_root.rglob("*.py")))


def _is_never_annotation(expr: ast.expr | None) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id in _NEVER_NAMES
    return isinstance(expr, ast.Attribute) and expr.attr in _NEVER_NAMES


def _body_only_raises(stmts: list[ast.stmt]) -> bool:
    has_raise = False
    stack: list[ast.AST] = list(stmts)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom)):
            return False
        if isinstance(node, ast.Raise):
            has_raise = True
        stack.extend(ast.iter_child_nodes(node))
    return has_raise


def _check_getattr_fn(
    node: ast.FunctionDef, *, is_method: bool, rel: str, out: list[LintIssue]
) -> None:
    if node.name != "__getattr__" or not _body_only_raises(node.body):
        return
    params = [*node.args.posonlyargs, *node.args.args]
    name_arg = params[1] if is_method and len(params) >= 2 else (params[0] if params else None)
    if (
        name_arg is not None
        and _is_never_annotation(name_arg.annotation)
        and _is_never_annotation(node.returns)
    ):
        return
    out.append(
        LintIssue(
            rule="getattr-never-return",
            path=rel,
            line=node.lineno,
            message=(
                "unconditional-raising `__getattr__` must annotate `(self, name: Never) -> Never` "
                "(or `(name: Never) -> Never` at module level) so typos fail statically"
            ),
        )
    )


def check_getattr_never_return(tree: ast.Module, rel: str, out: list[LintIssue]) -> None:
    """Require raising-only `__getattr__` in `python/pgdorm/` to take and return `Never`."""
    if not rel.startswith("python/pgdorm/"):
        return
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            _check_getattr_fn(stmt, is_method=False, rel=rel, out=out)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    _check_getattr_fn(item, is_method=True, rel=rel, out=out)


# --- Griffe-backed public-API `object` annotation collector (Wall 4) ---


def _is_overload_fn(node: _FnDef) -> bool:
    for dec in node.decorator_list:
        if (isinstance(dec, ast.Name) and dec.id == "overload") or (
            isinstance(dec, ast.Attribute) and dec.attr == "overload"
        ):
            return True
    return False


def _base_expr_name(expr: ast.expr) -> str | None:
    if isinstance(expr, ast.Subscript):
        expr = expr.value
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def _is_existential_subscript(node: ast.Subscript) -> bool:
    name = _base_expr_name(node.value)
    return (
        name in _EXISTENTIAL_CONTAINERS
        and isinstance(node.slice, ast.Name)
        and node.slice.id == "object"
    )


def _collect_object_names(expr: ast.expr | None) -> list[tuple[int, int]]:
    if expr is None:
        return []
    hits: list[tuple[int, int]] = []
    stack: list[ast.AST] = [expr]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Subscript) and _is_existential_subscript(node):
            continue
        if isinstance(node, ast.Name) and node.id == "object":
            hits.append((node.lineno, node.col_offset))
            continue
        stack.extend(ast.iter_child_nodes(node))
    return hits


def _record_ann_hits(
    ann: ast.expr | None,
    rel: str,
    label: str,
    seen: set[tuple[str, int, int]],
    out: list[tuple[str, int, str]],
) -> None:
    for lineno, col in _collect_object_names(ann):
        key = (rel, lineno, col)
        if key not in seen:
            seen.add(key)
            out.append((rel, lineno, label))


def _fn_annotations(fn: _FnDef) -> list[ast.expr | None]:
    args = [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]
    if fn.args.vararg is not None:
        args.append(fn.args.vararg)
    if fn.args.kwarg is not None:
        args.append(fn.args.kwarg)
    anns: list[ast.expr | None] = [a.annotation for a in args if a.arg not in ("self", "cls")]
    anns.append(fn.returns)
    return anns


def _collect_fn_group_hits(
    fns: list[_FnDef],
    rel: str,
    owner: str,
    seen: set[tuple[str, int, int]],
    out: list[tuple[str, int, str]],
) -> None:
    overloads = [fn for fn in fns if _is_overload_fn(fn)]
    for fn in overloads or fns:
        label = f"{owner}.{fn.name}"
        for ann in _fn_annotations(fn):
            _record_ann_hits(ann, rel, label, seen, out)


def _is_public_member_name(name: str) -> bool:
    if not name.startswith("_"):
        return True
    return name.startswith("__") and name.endswith("__") and name not in _EXEMPT_DUNDERS


def _collect_class_hits(
    cls_node: ast.ClassDef,
    rel: str,
    seen: set[tuple[str, int, int]],
    out: list[tuple[str, int, str]],
) -> None:
    methods: dict[str, list[_FnDef]] = {}
    for item in cls_node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_public_member_name(item.name):
                methods.setdefault(item.name, []).append(item)
        elif (
            isinstance(item, ast.AnnAssign)
            and isinstance(item.target, ast.Name)
            and not item.target.id.startswith("_")
        ):
            _record_ann_hits(item.annotation, rel, f"{cls_node.name}.{item.target.id}", seen, out)
    for fns in methods.values():
        _collect_fn_group_hits(fns, rel, cls_node.name, seen, out)


def _parse_top_level_defs(
    path: Path, cache: dict[Path, dict[str, list[ast.stmt]]]
) -> dict[str, list[ast.stmt]]:
    if path not in cache:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        defs: dict[str, list[ast.stmt]] = {}
        for stmt in tree.body:
            if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                defs.setdefault(stmt.name, []).append(stmt)
            elif isinstance(stmt, ast.TypeAlias):
                defs.setdefault(stmt.name.id, []).append(stmt)
        cache[path] = defs
    return cache[path]


def _relative_pkg_path(obj: griffe.Object, pkg_root: Path) -> tuple[Path, str] | None:
    try:
        fpath = object_filepath(obj).resolve()
        rel = fpath.relative_to(pkg_root.resolve()).as_posix()
    except ValueError:
        return None
    return fpath, rel


def _record_griffe_target(
    target: griffe.Object,
    mod_name: str,
    pkg_root: Path,
    *,
    classes: dict[tuple[Path, str, str], None],
    fns: dict[tuple[Path, str, str], str],
    aliases: dict[tuple[Path, str, str], None],
) -> None:
    loc = _relative_pkg_path(target, pkg_root)
    if loc is None:
        return
    fpath, rel = loc
    if isinstance(target, griffe.Class):
        classes[(fpath, rel, target.name)] = None
        for base in target.mro():
            if (bloc := _relative_pkg_path(base, pkg_root)) is not None:
                classes[(bloc[0], bloc[1], base.name)] = None
    elif isinstance(target, griffe.Function):
        owner = target.parent.path if target.parent is not None else mod_name
        fns[(fpath, rel, target.name)] = owner
    elif isinstance(target, griffe.TypeAlias):
        aliases[(fpath, rel, target.name)] = None


def _collect_facade_griffe_targets(
    mod_name: str,
    pkg_root: Path,
    *,
    classes: dict[tuple[Path, str, str], None],
    fns: dict[tuple[Path, str, str], str],
    aliases: dict[tuple[Path, str, str], None],
) -> None:
    try:
        mod = get_module(mod_name, search_root=pkg_root.parent)
    except ValueError:
        return
    for sym in mod.exports or ():
        if not isinstance(sym, str):
            continue
        member = mod.members.get(sym)
        if member is None:
            continue
        target = unwrap_alias(member)
        _record_griffe_target(target, mod_name, pkg_root, classes=classes, fns=fns, aliases=aliases)


def _collect_griffe_public_targets(
    pkg_root: Path,
) -> tuple[
    dict[tuple[Path, str, str], None],
    dict[tuple[Path, str, str], str],
    dict[tuple[Path, str, str], None],
]:
    classes: dict[tuple[Path, str, str], None] = {}
    fns: dict[tuple[Path, str, str], str] = {}
    aliases: dict[tuple[Path, str, str], None] = {}
    pkg_name = pkg_root.name
    for suffix in _PUBLIC_FACADE_SUFFIXES:
        mod_name = f"{pkg_name}.{suffix}" if suffix else pkg_name
        _collect_facade_griffe_targets(
            mod_name, pkg_root, classes=classes, fns=fns, aliases=aliases
        )
    return classes, fns, aliases


def _collect_target_class_hits(
    classes: dict[tuple[Path, str, str], None],
    ast_cache: dict[Path, dict[str, list[ast.stmt]]],
    seen: set[tuple[str, int, int]],
    out: list[tuple[str, int, str]],
) -> None:
    for fpath, rel, cls_name in sorted(classes):
        for node in _parse_top_level_defs(fpath, ast_cache).get(cls_name, ()):
            if isinstance(node, ast.ClassDef):
                _collect_class_hits(node, rel, seen, out)


def _collect_target_fn_hits(
    fns: dict[tuple[Path, str, str], str],
    ast_cache: dict[Path, dict[str, list[ast.stmt]]],
    seen: set[tuple[str, int, int]],
    out: list[tuple[str, int, str]],
) -> None:
    for (fpath, rel, fn_name), owner in sorted(fns.items()):
        fn_nodes = [
            n
            for n in _parse_top_level_defs(fpath, ast_cache).get(fn_name, ())
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        if fn_nodes:
            _collect_fn_group_hits(fn_nodes, rel, owner, seen, out)


def _collect_target_alias_hits(
    aliases: dict[tuple[Path, str, str], None],
    ast_cache: dict[Path, dict[str, list[ast.stmt]]],
    seen: set[tuple[str, int, int]],
    out: list[tuple[str, int, str]],
) -> None:
    for fpath, rel, alias_name in sorted(aliases):
        for node in _parse_top_level_defs(fpath, ast_cache).get(alias_name, ()):
            if isinstance(node, ast.TypeAlias):
                _record_ann_hits(node.value, rel, node.name.id, seen, out)


def collect_public_object_hits(pkg_root: Path) -> tuple[tuple[str, int, str], ...]:
    """Return `(rel_path, line, symbol)` for every non-exempt public-API `object` annotation."""
    if not (pkg_root / "__init__.py").is_file():
        return ()
    classes, fns, aliases = _collect_griffe_public_targets(pkg_root)
    ast_cache: dict[Path, dict[str, list[ast.stmt]]] = {}
    seen: set[tuple[str, int, int]] = set()
    out: list[tuple[str, int, str]] = []
    _collect_target_class_hits(classes, ast_cache, seen, out)
    _collect_target_fn_hits(fns, ast_cache, seen, out)
    _collect_target_alias_hits(aliases, ast_cache, seen, out)
    out.sort()
    return tuple(out)


def count_public_objects(pkg_root: Path) -> int:
    """Count non-exempt `object` annotations on statically visible public APIs."""
    return len(collect_public_object_hits(pkg_root))


_AST_OBJECT_PARAM_NAMES: frozenset[str] = frozenset({"stmt", "query", "source", "target"})


def _count_file_ast_object_params(path: Path) -> int:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.arg)
        and node.arg in _AST_OBJECT_PARAM_NAMES
        and isinstance(node.annotation, ast.Name)
        and node.annotation.id == "object"
    )


def count_ast_object_params(pkg_root: Path) -> int:
    """Count `stmt`/`query`/`source`/`target` parameters annotated `object` in `python/pgdorm/`."""
    return sum(_count_file_ast_object_params(p) for p in sorted(pkg_root.rglob("*.py")))


_PATH_STR_SCAN_PREFIXES: tuple[str, ...] = ("python/", "tools/", "bench/")


def _flatten_union_members(expr: ast.expr) -> list[ast.expr]:
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
        return [*_flatten_union_members(expr.left), *_flatten_union_members(expr.right)]
    if isinstance(expr, ast.Subscript) and _base_expr_name(expr.value) == "Union":
        elts = expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
        members: list[ast.expr] = []
        for elt in elts:
            members.extend(_flatten_union_members(elt))
        return members
    return [expr]


def _is_path_or_str_union(expr: ast.expr) -> bool:
    if not (
        (isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr))
        or (isinstance(expr, ast.Subscript) and _base_expr_name(expr.value) == "Union")
    ):
        return False
    members = _flatten_union_members(expr)
    names = {
        m.id if isinstance(m, ast.Name) else (m.attr if isinstance(m, ast.Attribute) else None)
        for m in members
    }
    return "Path" in names and "str" in names


def _check_ann_path_str(
    ann: ast.expr | None, rel: str, seen_lines: set[int], out: list[LintIssue]
) -> None:
    if ann is None:
        return
    stack: list[ast.AST] = [ann]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.expr) and _is_path_or_str_union(node):
            if node.lineno not in seen_lines:
                seen_lines.add(node.lineno)
                out.append(
                    LintIssue(
                        rule="no-path-str-union",
                        path=rel,
                        line=node.lineno,
                        message=(
                            "annotation combines `Path` and `str`; convert strings to `Path` "
                            "once at the package boundary and accept `Path` only internally"
                        ),
                    )
                )
            continue
        stack.extend(ast.iter_child_nodes(node))


def check_no_path_str_union(tree: ast.Module, rel: str, out: list[LintIssue]) -> None:
    """Reject any annotation union combining `Path` and `str` in `python/`, `tools/`, `bench/`."""
    if not rel.startswith(_PATH_STR_SCAN_PREFIXES):
        return
    seen_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for ann in _fn_annotations(node):
                _check_ann_path_str(ann, rel, seen_lines, out)
        elif isinstance(node, ast.AnnAssign):
            _check_ann_path_str(node.annotation, rel, seen_lines, out)
        elif isinstance(node, ast.TypeAlias):
            _check_ann_path_str(node.value, rel, seen_lines, out)


def _is_protocol_class(node: ast.ClassDef) -> bool:
    return any(_base_expr_name(base) == "Protocol" for base in node.bases)


def check_no_duplicate_protocols(pkg_root: Path, *, root: Path, out: list[LintIssue]) -> None:
    """Reject any `Protocol` class name defined more than once across `python/pgdorm/`."""
    defs: dict[str, list[tuple[str, int]]] = {}
    for path in sorted(pkg_root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and _is_protocol_class(node):
                defs.setdefault(node.name, []).append((rel, node.lineno))
    for name, locs in sorted(defs.items()):
        if len(locs) < 2:
            continue
        first_rel, first_line = locs[0]
        for dup_rel, dup_line in locs[1:]:
            out.append(
                LintIssue(
                    rule="duplicate-protocol",
                    path=dup_rel,
                    line=dup_line,
                    message=(
                        f"Protocol `{name}` is already defined at {first_rel}:{first_line}; "
                        "share one Protocol in a lower layer or use a concrete type"
                    ),
                )
            )


__all__ = [
    "TY_IGNORE_BOUNDARY_THRESHOLD",
    "check_getattr_never_return",
    "check_no_duplicate_protocols",
    "check_no_path_str_union",
    "check_ty_ignore_comments",
    "collect_public_object_hits",
    "count_ast_object_params",
    "count_public_objects",
    "count_ty_ignores",
]
