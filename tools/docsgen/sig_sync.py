"""Griffe-resolved signature renderer for `<!-- dorm:sig <pkg>:<Symbol> -->` regions."""

import ast
import textwrap
from functools import cache
from pathlib import Path
from typing import Any

import griffe

from _compat import frozendict
from api_index import object_filepath, resolve_member
from docsgen.paths import REPO_ROOT, rel_link
from docsgen.reference_check import BUILTIN_DOC_PREFIXES, REFERENCE_DIR
from docsgen.regions import Region
from docsgen.test_code_sync import strip_noqa_comments
from docsgen.usage_index import render_symbol_used_in

PYTHON_ROOT = REPO_ROOT / "python"
VALID_PACKAGES = frozenset(
    {
        "pgdorm",
        "pgdorm.enums",
        "pgdorm.errors",
        "pgdorm.fn",
        "pgdorm.types",
        "pgdorm.migrate",
        "pgdorm.runtime",
        "pgdorm.typing",
        "pgdorm.testing",
    }
)
_KEEP_METHOD_DECORATORS = frozenset({"overload", "classmethod", "staticmethod", "property"})
_ENUM_BASES = frozenset({"Enum", "IntEnum", "StrEnum"})
_MAX_CONSTANT_LINES = 3
_RUNTIME_REF_DOC = REFERENCE_DIR / "runtime-and-pool.md"
_SHARED_EXECUTOR_MIXINS: frozendict[str, tuple[str, str]] = frozendict(
    {
        "_ReadExecutor": ("ReadPool", "ReadPool"),
        "_WriteExecutor": ("Pool", "Pool"),
    }
)
_SHARED_MIXIN_ORDER: tuple[str, ...] = ("_ReadExecutor", "_WriteExecutor")


@cache
def _parse_file(path: Path) -> tuple[ast.Module, tuple[str, ...]]:
    text = path.read_text(encoding="utf-8")
    return ast.parse(text, filename=str(path)), tuple(text.splitlines())


def _is_named_def(stmt: ast.stmt, symbol: str) -> bool:
    if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return stmt.name == symbol
    if isinstance(stmt, ast.TypeAlias):
        return stmt.name.id == symbol
    if isinstance(stmt, ast.AnnAssign):
        return isinstance(stmt.target, ast.Name) and stmt.target.id == symbol
    if isinstance(stmt, ast.Assign):
        return any(isinstance(t, ast.Name) and t.id == symbol for t in stmt.targets)
    return False


def _ast_defs_for_griffe(
    obj: griffe.Object,
) -> tuple[Path, tuple[str, ...], list[ast.stmt]]:
    path = object_filepath(obj)
    tree, lines = _parse_file(path)
    defs = [s for s in tree.body if _is_named_def(s, obj.name)]
    if not defs and obj.lineno is not None:
        defs = [s for s in tree.body if s.lineno == obj.lineno]
    return path, lines, defs


def resolve_symbol(
    mod_name: str,
    symbol: str,
) -> tuple[Path, tuple[str, ...], list[ast.stmt]]:
    """Resolve `(mod_name, symbol)` via Griffe to its defining `(path, lines, ast_nodes)`."""
    try:
        member, target = resolve_member(mod_name, symbol)
    except ValueError as exc:
        raise ValueError(f"dorm:sig: {exc}") from exc
    if target.is_module:
        parent = member.parent
        if parent is None:
            raise ValueError(f"dorm:sig: module re-export `{mod_name}:{symbol}` has no parent")
        path = object_filepath(parent)
        tree, lines = _parse_file(path)
        imp_defs: list[ast.stmt] = [
            s
            for s in tree.body
            if isinstance(s, (ast.Import, ast.ImportFrom))
            and any((a.asname or a.name) == symbol for a in s.names)
        ]
        if imp_defs:
            return path, lines, imp_defs
    path, lines, defs = _ast_defs_for_griffe(target)
    if not defs:
        raise ValueError(f"dorm:sig: symbol `{symbol}` not found in `{mod_name}` ({path})")
    return path, lines, defs


def _decorator_name(dec: ast.expr) -> str | None:
    target = dec.func if isinstance(dec, ast.Call) else dec
    return (
        target.id
        if isinstance(target, ast.Name)
        else (target.attr if isinstance(target, ast.Attribute) else None)
    )


def _slice_lines(lines: tuple[str, ...], start: int, end: int) -> str:
    return textwrap.dedent("\n".join(lines[start - 1 : end]))


def _header_end_line(lines: tuple[str, ...], start: int, body_start: int) -> int:
    end = body_start - 1
    while end > start:
        stripped = lines[end - 1].strip()
        if stripped and not stripped.startswith("#"):
            break
        end -= 1
    return end


def _extract_header(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    lines: tuple[str, ...],
) -> str:
    first_stmt = node.body[0]
    prefix_on_stmt_line = lines[first_stmt.lineno - 1][: first_stmt.col_offset]
    if first_stmt.lineno == node.lineno or prefix_on_stmt_line.strip():
        header_lines = [*lines[node.lineno - 1 : first_stmt.lineno - 1], prefix_on_stmt_line]
    else:
        end = _header_end_line(lines, node.lineno, first_stmt.lineno)
        header_lines = list(lines[node.lineno - 1 : end])
    last, sep, _ = header_lines[-1].split("#", 1)[0].rpartition(":")
    if sep:
        header_lines[-1] = f"{last}:"
    return textwrap.dedent("\n".join(header_lines)).rstrip()


def _render_func(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    lines: tuple[str, ...],
    indent: str = "",
) -> str:
    decs = [
        _slice_lines(lines, d.lineno, d.end_lineno or d.lineno)
        for d in node.decorator_list
        if _decorator_name(d) in _KEEP_METHOD_DECORATORS
    ]
    header = f"{_extract_header(node, lines)} ..."
    block = "\n".join([*decs, header])
    return textwrap.indent(block, indent) if indent else block


def _render_functions(
    nodes: list[ast.FunctionDef | ast.AsyncFunctionDef], lines: tuple[str, ...]
) -> str:
    overloads = [
        n for n in nodes if any(_decorator_name(d) == "overload" for d in n.decorator_list)
    ]
    return "\n\n".join(_render_func(n, lines) for n in (overloads or [nodes[-1]]))


def _base_names(node: ast.ClassDef) -> tuple[str, ...]:
    names: list[str] = []
    for base in node.bases:
        target = base.value if isinstance(base, ast.Subscript) else base
        if isinstance(target, ast.Name):
            names.append(target.id)
        elif isinstance(target, ast.Attribute):
            names.append(target.attr)
    return tuple(dict.fromkeys(names))


def _public_ann_fields(node: ast.ClassDef, lines: tuple[str, ...]) -> list[str]:
    return [
        textwrap.indent(_slice_lines(lines, s.lineno, s.end_lineno or s.lineno), "    ")
        for s in node.body
        if isinstance(s, ast.AnnAssign)
        and isinstance(s.target, ast.Name)
        and not s.target.id.startswith("_")
    ]


def _enum_members(node: ast.ClassDef, lines: tuple[str, ...]) -> list[str]:
    return [
        textwrap.indent(_slice_lines(lines, s.lineno, s.end_lineno or s.lineno), "    ")
        for s in node.body
        if isinstance(s, ast.Assign)
        and all(isinstance(t, ast.Name) and not t.id.startswith("_") for t in s.targets)
    ]


def _collect_method_groups(
    node: ast.ClassDef,
    *,
    is_protocol: bool,
) -> dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]]:
    groups: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for stmt in node.body:
        if not isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        is_dunder = stmt.name.startswith("__") and stmt.name.endswith("__")
        if stmt.name.startswith("_") and not (is_protocol and is_dunder):
            continue
        groups.setdefault(stmt.name, []).append(stmt)
    return groups


def _render_method_groups(
    groups: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]],
    lines: tuple[str, ...],
) -> list[str]:
    out: list[str] = []
    for methods in groups.values():
        overloads = [
            m for m in methods if any(_decorator_name(d) == "overload" for d in m.decorator_list)
        ]
        selected = overloads or [methods[-1]]
        out.extend(_render_func(m, lines, indent="    ") for m in selected)
    return out


def _inherited_private_mixin_methods(
    g_cls: griffe.Class,
    seen_methods: set[str],
    seen_classes: set[str],
    *,
    owner_name: str,
) -> list[str]:
    out: list[str] = []
    for base in g_cls.resolved_bases:
        if not isinstance(base, griffe.Class):
            continue
        bname = base.name
        if bname in _SHARED_EXECUTOR_MIXINS and _SHARED_EXECUTOR_MIXINS[bname][0] != owner_name:
            continue
        if not (bname.startswith("_") or bname.endswith("Mixin")) or bname in seen_classes:
            continue
        seen_classes.add(bname)
        _, base_lines, base_defs = _ast_defs_for_griffe(base)
        base_cls = next((d for d in base_defs if isinstance(d, ast.ClassDef)), None)
        if base_cls is None:
            continue
        groups = {
            k: v
            for k, v in _collect_method_groups(base_cls, is_protocol=False).items()
            if k not in seen_methods
        }
        seen_methods.update(groups)
        out.extend(_render_method_groups(groups, base_lines))
        out.extend(
            _inherited_private_mixin_methods(
                base, seen_methods, seen_classes, owner_name=owner_name
            )
        )
    return out


def _collect_shared_mixins(
    g_cls: griffe.Class,
    found: set[str],
    seen_classes: set[str],
) -> None:
    for base in g_cls.resolved_bases:
        if not isinstance(base, griffe.Class) or base.name in seen_classes:
            continue
        seen_classes.add(base.name)
        if base.name in _SHARED_EXECUTOR_MIXINS:
            found.add(base.name)
        _collect_shared_mixins(base, found, seen_classes)


def _format_inherited_mixin_links(mixins: tuple[str, ...], *, src: Path | None) -> str:
    if not mixins:
        return ""
    prefix = "" if src is None or src == _RUNTIME_REF_DOC else rel_link(src, _RUNTIME_REF_DOC)
    links = [
        f"[`{_SHARED_EXECUTOR_MIXINS[m][0]}`]({prefix}#{_SHARED_EXECUTOR_MIXINS[m][1]})"
        for m in mixins
    ]
    joined = " and ".join(links)
    return f"Inherited executor methods: see {joined}."


def _class_methods(
    node: ast.ClassDef,
    lines: tuple[str, ...],
    *,
    is_protocol: bool,
    g_cls: griffe.Class | None,
) -> list[str]:
    groups = _collect_method_groups(node, is_protocol=is_protocol)
    inherited = (
        _inherited_private_mixin_methods(g_cls, set(groups), {node.name}, owner_name=node.name)
        if g_cls is not None
        else []
    )
    return _render_method_groups(groups, lines) + inherited


def _own_init_defs(node: ast.ClassDef) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        s
        for s in node.body
        if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef) and s.name == "__init__"
    ]


def _has_init_false_dataclass(node: ast.ClassDef) -> bool:
    for dec in node.decorator_list:
        if _decorator_name(dec) != "dataclass" or not isinstance(dec, ast.Call):
            continue
        for kw in dec.keywords:
            if kw.arg == "init" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                return True
    return False


def _custom_init_methods(
    node: ast.ClassDef, lines: tuple[str, ...], *, g_cls: griffe.Class | None
) -> list[str]:
    inits = _own_init_defs(node)
    if inits:
        return _render_method_groups({"__init__": inits}, lines)
    if not _has_init_false_dataclass(node) or g_cls is None:
        return []
    for base in g_cls.resolved_bases:
        if not base.name.startswith("_"):
            continue
        _, base_lines, base_defs = _ast_defs_for_griffe(base)
        base_cls = next((d for d in base_defs if isinstance(d, ast.ClassDef)), None)
        if base_cls is not None and (base_inits := _own_init_defs(base_cls)):
            return _render_method_groups({"__init__": base_inits}, base_lines)
    return []


def _render_class(node: ast.ClassDef, lines: tuple[str, ...], *, g_cls: griffe.Class | None) -> str:
    bases, header = _base_names(node), _extract_header(node, lines)
    dc_decs = [
        _slice_lines(lines, d.lineno, d.end_lineno or d.lineno)
        for d in node.decorator_list
        if _decorator_name(d) == "dataclass"
    ]
    if dc_decs:
        custom_init = _custom_init_methods(node, lines, g_cls=g_cls)
        fields = _public_ann_fields(node, lines)
        body = (
            [*custom_init, *fields]
            if custom_init
            else (fields or _class_methods(node, lines, is_protocol=False, g_cls=g_cls))
        )
        prefix = "\n".join([*dc_decs, header])
        return f"{prefix}\n" + "\n".join(body) if body else f"{prefix} ..."
    if node.name.endswith(("Error", "Exception")) or any(
        b.endswith(("Error", "Exception")) for b in bases
    ):
        return f"{header} ..."
    if any(b in _ENUM_BASES for b in bases):
        members = _enum_members(node, lines)
        return f"{header}\n" + "\n".join(members) if members else f"{header} ..."
    body_parts = _public_ann_fields(node, lines) + _class_methods(
        node, lines, is_protocol="Protocol" in bases, g_cls=g_cls
    )
    return f"{header}\n" + "\n".join(body_parts) if body_parts else f"{header} ..."


def _collection_len(expr: ast.expr | None) -> int | None:
    if isinstance(expr, ast.Tuple | ast.List | ast.Set):
        return len(expr.elts)
    if isinstance(expr, ast.Dict):
        return len(expr.keys)
    if isinstance(expr, ast.Call) and len(expr.args) == 1 and not expr.keywords:
        return _collection_len(expr.args[0])
    return None


def _render_constant(node: ast.Assign | ast.AnnAssign, lines: tuple[str, ...]) -> str:
    end = node.end_lineno or node.lineno
    if end - node.lineno + 1 <= _MAX_CONSTANT_LINES:
        return _slice_lines(lines, node.lineno, end)
    n = _collection_len(node.value)
    suffix = f"  # {n} {'entry' if n == 1 else 'entries'}" if n is not None else ""
    if isinstance(node, ast.AnnAssign):
        lhs = f"{ast.unparse(node.target)}: {ast.unparse(node.annotation)}"
        return lhs if node.value is None else f"{lhs} = ...{suffix}"
    return f"{' = '.join(ast.unparse(t) for t in node.targets)} = ...{suffix}"


def extract_symbol_doc(pkg: str, symbol: str) -> str | None:
    """Return docstring for `pkg:symbol` via Griffe, never falling back to builtin docs."""
    try:
        _, target = resolve_member(pkg, symbol)
    except ValueError as exc:
        raise ValueError(f"dorm:sig: {exc}") from exc
    if not isinstance(target, (griffe.Function, griffe.Class)):
        return None
    doc = target.docstring.value if target.docstring is not None else ""
    first_line = doc.strip().splitlines()[0].strip() if doc else ""
    if not first_line or any(first_line.startswith(p) for p in BUILTIN_DOC_PREFIXES):
        return None
    return first_line


def render_symbol_code(pkg: str, symbol: str) -> str:
    """Return `ast.parse`-valid Python 3.14+ signature source for `pkg:symbol`."""
    if pkg not in VALID_PACKAGES:
        raise ValueError(
            f"dorm:sig: unsupported package `{pkg}` (expected {sorted(VALID_PACKAGES)})"
        )
    _, target = resolve_member(pkg, symbol)
    _, lines, nodes = resolve_symbol(pkg, symbol)
    first = nodes[0]
    if isinstance(first, ast.FunctionDef | ast.AsyncFunctionDef):
        funcs = [n for n in nodes if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
        rendered = _render_functions(funcs, lines)
    elif isinstance(first, ast.ClassDef):
        g_cls = target if isinstance(target, griffe.Class) else None
        rendered = _render_class(first, lines, g_cls=g_cls)
    elif isinstance(first, ast.Assign | ast.AnnAssign):
        rendered = _render_constant(first, lines)
    else:
        rendered = _slice_lines(lines, first.lineno, first.end_lineno or first.lineno)
    return strip_noqa_comments(rendered)


def _inherited_shared_mixins_for(pkg: str, symbol: str) -> tuple[str, ...]:
    _, target = resolve_member(pkg, symbol)
    if not isinstance(target, griffe.Class):
        return ()
    found: set[str] = set()
    _collect_shared_mixins(target, found, {target.name})
    return tuple(
        m
        for m in _SHARED_MIXIN_ORDER
        if m in found and _SHARED_EXECUTOR_MIXINS[m][0] != target.name
    )


def render_sig(ctx: Any, region: Region) -> str:
    """Render a `<!-- dorm:sig <pkg>:<Symbol> -->` region."""
    if not region.positional:
        raise ValueError("dorm:sig requires `<pkg>:<Symbol>` argument")
    pkg, sep, symbol = region.positional[0].partition(":")
    if not sep or not pkg or not symbol:
        raise ValueError(f"dorm:sig: invalid target `{region.positional[0]}`")
    parts = [f'```python title="signature"\n{render_symbol_code(pkg, symbol)}\n```']
    src = ctx.src if hasattr(ctx, "src") else None
    if inherited := _format_inherited_mixin_links(
        _inherited_shared_mixins_for(pkg, symbol), src=src
    ):
        parts.append(inherited)
    if src is not None and (used_in := render_symbol_used_in(pkg, symbol, src=src)):
        parts.append(used_in)
    return "\n\n".join(parts)
