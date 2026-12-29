"""Four-Wall typing-incentive lint rules and pure-AST public-`object` collector."""

import ast
import io
import re
import tokenize
from collections.abc import Sequence
from pathlib import Path

from repo_lint_ast import LintIssue, has_coverage_reason, has_typing_boundary_comment

_TY_IGNORE_BARE_RE = re.compile(r"#\s*ty:\s*ignore\b(?!\[)")
_TY_IGNORE_BRACKET_RE = re.compile(r"#\s*ty:\s*ignore\[")
_COVERAGE_PRAGMA_RE = re.compile(r"#\s*pragma:\s*no\s+cover\b")
_NEVER_NAMES: frozenset[str] = frozenset({"Never", "NoReturn"})

TY_IGNORE_BOUNDARY_THRESHOLD = 20

_PUBLIC_FACADES: tuple[str, ...] = (
    "__init__.py",
    "enums.py",
    "typing.py",
    "model/__init__.py",
    "query/__init__.py",
    "runtime/__init__.py",
    "migrate/__init__.py",
    "migrate/enums.py",
    "testing/__init__.py",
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


# --- Pure-AST public-API `object` annotation collector (Wall 4) ---


def _module_name(pkg_root: Path, path: Path) -> str:
    rel_parts = path.relative_to(pkg_root).with_suffix("").parts
    if rel_parts[-1] == "__init__":
        rel_parts = rel_parts[:-1]
    return ".".join((pkg_root.name, *rel_parts))


def _resolve_relative_module(cur_mod: str, is_pkg: bool, level: int, module: str | None) -> str:
    parts = cur_mod.split(".")
    base = parts if is_pkg else parts[:-1]
    drop = level - 1
    prefix = base[: len(base) - drop] if drop > 0 else base
    return ".".join((*prefix, module)) if module else ".".join(prefix)


def _record_import_from(
    stmt: ast.ImportFrom,
    mod_name: str,
    *,
    is_pkg: bool,
    imports: dict[str, tuple[str, str]],
) -> None:
    target = (
        _resolve_relative_module(mod_name, is_pkg, stmt.level, stmt.module)
        if stmt.level > 0
        else (stmt.module or "")
    )
    for alias in stmt.names:
        if alias.name != "*":
            imports[alias.asname or alias.name] = (target, alias.name)


def _index_module(
    tree: ast.Module, mod_name: str, *, is_pkg: bool
) -> tuple[dict[str, tuple[str, str]], dict[str, list[ast.stmt]]]:
    imports: dict[str, tuple[str, str]] = {}
    defs: dict[str, list[ast.stmt]] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom):
            _record_import_from(stmt, mod_name, is_pkg=is_pkg, imports=imports)
        elif isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            defs.setdefault(stmt.name, []).append(stmt)
        elif isinstance(stmt, ast.TypeAlias):
            defs.setdefault(stmt.name.id, []).append(stmt)
    return imports, defs


def _dunder_all_expr(stmt: ast.stmt) -> ast.expr | None:
    if isinstance(stmt, ast.Assign):
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets):
            return stmt.value
    elif (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and stmt.target.id == "__all__"
    ):
        return stmt.value
    return None


def _extract_dunder_all_names(tree: ast.Module) -> list[str]:
    for stmt in tree.body:
        val = _dunder_all_expr(stmt)
        if isinstance(val, (ast.List, ast.Tuple)):
            return [
                e.value
                for e in val.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            ]
    return []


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


class _PackageIndex:
    __slots__ = ("defs", "imports", "rels", "trees")

    def __init__(self, pkg_root: Path) -> None:
        self.trees: dict[str, ast.Module] = {}
        self.rels: dict[str, str] = {}
        self.imports: dict[str, dict[str, tuple[str, str]]] = {}
        self.defs: dict[str, dict[str, list[ast.stmt]]] = {}
        for path in sorted(pkg_root.rglob("*.py")):
            mod = _module_name(pkg_root, path)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            self.trees[mod] = tree
            self.rels[mod] = path.relative_to(pkg_root).as_posix()
            imp, df = _index_module(tree, mod, is_pkg=(path.name == "__init__.py"))
            self.imports[mod] = imp
            self.defs[mod] = df

    def resolve(self, mod: str, name: str) -> tuple[str, list[ast.stmt]] | None:
        seen: set[tuple[str, str]] = set()
        cur_mod, cur_name = mod, name
        while (cur_mod, cur_name) not in seen:
            seen.add((cur_mod, cur_name))
            mod_defs = self.defs.get(cur_mod)
            if mod_defs and cur_name in mod_defs:
                return cur_mod, mod_defs[cur_name]
            imp = self.imports.get(cur_mod, {}).get(cur_name)
            if imp is None:
                return None
            cur_mod, cur_name = imp
        return None


def _resolved_class_bases(
    idx: _PackageIndex, mod: str, cls_node: ast.ClassDef
) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for base in cls_node.bases:
        bname = _base_expr_name(base)
        resolved = idx.resolve(mod, bname) if bname else None
        if resolved is None:
            continue
        rmod, rnodes = resolved
        found.extend((rmod, n.name) for n in rnodes if isinstance(n, ast.ClassDef))
    return found


def _expand_class_closure(
    idx: _PackageIndex, seed_classes: set[tuple[str, str]]
) -> set[tuple[str, str]]:
    closure: set[tuple[str, str]] = set(seed_classes)
    queue: list[tuple[str, str]] = list(seed_classes)
    while queue:
        mod, name = queue.pop()
        for node in idx.defs.get(mod, {}).get(name, ()):
            if not isinstance(node, ast.ClassDef):
                continue
            for pair in _resolved_class_bases(idx, mod, node):
                if pair not in closure:
                    closure.add(pair)
                    queue.append(pair)
    return closure


def _seed_facade_exports(
    idx: _PackageIndex, pkg_root: Path
) -> tuple[
    set[tuple[str, str]],
    dict[tuple[str, str], list[_FnDef]],
    list[tuple[str, ast.TypeAlias]],
]:
    public_classes: set[tuple[str, str]] = set()
    public_fns: dict[tuple[str, str], list[_FnDef]] = {}
    public_aliases: list[tuple[str, ast.TypeAlias]] = []
    for facade_rel in _PUBLIC_FACADES:
        fpath = pkg_root / facade_rel
        if not fpath.is_file():
            continue
        fmod = _module_name(pkg_root, fpath)
        _collect_facade_symbols(
            idx,
            fmod,
            public_classes=public_classes,
            public_fns=public_fns,
            public_aliases=public_aliases,
        )
    return public_classes, public_fns, public_aliases


def _collect_facade_symbols(
    idx: _PackageIndex,
    fmod: str,
    *,
    public_classes: set[tuple[str, str]],
    public_fns: dict[tuple[str, str], list[_FnDef]],
    public_aliases: list[tuple[str, ast.TypeAlias]],
) -> None:
    for sym in _extract_dunder_all_names(idx.trees[fmod]):
        resolved = idx.resolve(fmod, sym)
        if resolved is None:
            continue
        rmod, nodes = resolved
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                public_classes.add((rmod, node.name))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                public_fns.setdefault((rmod, node.name), []).append(node)
            elif isinstance(node, ast.TypeAlias):
                public_aliases.append((rmod, node))


def collect_public_object_hits(pkg_root: Path) -> tuple[tuple[str, int, str], ...]:
    """Return `(rel_path, line, symbol)` for every non-exempt public-API `object` annotation."""
    idx = _PackageIndex(pkg_root)
    public_classes, public_fns, public_aliases = _seed_facade_exports(idx, pkg_root)
    all_classes = _expand_class_closure(idx, public_classes)
    seen: set[tuple[str, int, int]] = set()
    out: list[tuple[str, int, str]] = []

    for mod, cls_name in sorted(all_classes):
        rel = idx.rels[mod]
        for node in idx.defs[mod][cls_name]:
            if isinstance(node, ast.ClassDef):
                _collect_class_hits(node, rel, seen, out)
    for (mod, _fn_name), fns in sorted(public_fns.items()):
        _collect_fn_group_hits(fns, idx.rels[mod], mod, seen, out)
    for mod, alias in public_aliases:
        _record_ann_hits(alias.value, idx.rels[mod], alias.name.id, seen, out)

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
