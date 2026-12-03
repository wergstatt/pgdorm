"""AST-backed signature renderer for `<!-- dorm:sig <pkg>:<Symbol> -->` regions."""

import ast
import textwrap
from functools import cache
from pathlib import Path
from typing import Any

from docsgen.paths import REPO_ROOT
from docsgen.regions import Region

PYTHON_ROOT = REPO_ROOT / "python"
VALID_PACKAGES = frozenset({"pgdorm", "pgdorm.migrate", "pgdorm.typing", "pgdorm.testing"})
_KEEP_METHOD_DECORATORS = frozenset({"overload", "classmethod", "staticmethod", "property"})
_ENUM_BASES = frozenset({"Enum", "IntEnum", "StrEnum"})


@cache
def _module_file(mod_name: str) -> Path | None:
    rel = Path(*mod_name.split("."))
    candidates = (
        PYTHON_ROOT / rel / "__init__.py",
        (PYTHON_ROOT / rel).with_suffix(".py"),
        (PYTHON_ROOT / rel).with_suffix(".pyi"),
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


@cache
def _parse_file(path: Path) -> tuple[ast.Module, tuple[str, ...]]:
    text = path.read_text(encoding="utf-8")
    return ast.parse(text, filename=str(path)), tuple(text.splitlines())


def _is_def_for(stmt: ast.stmt, symbol: str) -> bool:
    if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return stmt.name == symbol
    if isinstance(stmt, ast.TypeAlias):
        return stmt.name.id == symbol
    if isinstance(stmt, ast.AnnAssign):
        return isinstance(stmt.target, ast.Name) and stmt.target.id == symbol
    if isinstance(stmt, ast.Assign):
        return any(isinstance(t, ast.Name) and t.id == symbol for t in stmt.targets)
    if isinstance(stmt, ast.Import):
        return any((a.asname or a.name) == symbol for a in stmt.names)
    return False


def _find_import_target(tree: ast.Module, mod_name: str, symbol: str) -> tuple[str, str] | None:
    for stmt in tree.body:
        if not isinstance(stmt, ast.ImportFrom) or stmt.module is None:
            continue
        target_mod = stmt.module
        if stmt.level > 0:
            parts = mod_name.split(".")[: -stmt.level]
            target_mod = ".".join([*parts, stmt.module]) if parts else stmt.module
        for alias in stmt.names:
            if (alias.asname or alias.name) == symbol:
                return target_mod, alias.name
    return None


def resolve_symbol(
    mod_name: str,
    symbol: str,
    _seen: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[Path, tuple[str, ...], list[ast.stmt]]:
    """Resolve `(mod_name, symbol)` across re-exports to its defining AST node(s)."""
    key = (mod_name, symbol)
    if key in _seen:
        raise ValueError(f"dorm:sig: cyclic re-export for {mod_name}:{symbol}")
    path = _module_file(mod_name)
    if path is None:
        raise ValueError(f"dorm:sig: module not found: {mod_name}")
    tree, lines = _parse_file(path)
    defs = [s for s in tree.body if _is_def_for(s, symbol)]
    if defs:
        return path, lines, defs
    reexport = _find_import_target(tree, mod_name, symbol)
    if reexport is not None:
        return resolve_symbol(reexport[0], reexport[1], _seen | {key})
    raise ValueError(f"dorm:sig: symbol `{symbol}` not found in `{mod_name}` ({path})")


def _decorator_name(dec: ast.expr) -> str | None:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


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
    nodes: list[ast.FunctionDef | ast.AsyncFunctionDef],
    lines: tuple[str, ...],
) -> str:
    overloads = [
        n for n in nodes if any(_decorator_name(d) == "overload" for d in n.decorator_list)
    ]
    selected = overloads or [nodes[-1]]
    return "\n\n".join(_render_func(n, lines) for n in selected)


def _base_names(node: ast.ClassDef) -> set[str]:
    names: set[str] = set()
    for base in node.bases:
        target = base.value if isinstance(base, ast.Subscript) else base
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, ast.Attribute):
            names.add(target.attr)
    return names


def _public_ann_fields(node: ast.ClassDef, lines: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for stmt in node.body:
        if (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and not stmt.target.id.startswith("_")
        ):
            src = _slice_lines(lines, stmt.lineno, stmt.end_lineno or stmt.lineno)
            out.append(textwrap.indent(src, "    "))
    return out


def _enum_members(node: ast.ClassDef, lines: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for stmt in node.body:
        if isinstance(stmt, ast.Assign) and all(
            isinstance(t, ast.Name) and not t.id.startswith("_") for t in stmt.targets
        ):
            src = _slice_lines(lines, stmt.lineno, stmt.end_lineno or stmt.lineno)
            out.append(textwrap.indent(src, "    "))
    return out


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


def _module_name_from_path(path: Path) -> str:
    rel = path.relative_to(REPO_ROOT / "python").with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _inherited_private_mixin_methods(
    node: ast.ClassDef,
    def_mod: str,
    seen_methods: set[str],
    seen_classes: set[str],
) -> list[str]:
    out: list[str] = []
    for base in _base_names(node):
        if not base.startswith("_") or base in seen_classes:
            continue
        seen_classes.add(base)
        try:
            base_path, base_lines, base_defs = resolve_symbol(def_mod, base)
        except ValueError:
            continue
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
                base_cls, _module_name_from_path(base_path), seen_methods, seen_classes
            )
        )
    return out


def _class_methods(
    node: ast.ClassDef,
    lines: tuple[str, ...],
    *,
    is_protocol: bool,
    def_mod: str,
) -> list[str]:
    groups = _collect_method_groups(node, is_protocol=is_protocol)
    out = _render_method_groups(groups, lines)
    out.extend(_inherited_private_mixin_methods(node, def_mod, set(groups), {node.name}))
    return out


def _render_class(node: ast.ClassDef, lines: tuple[str, ...], *, def_mod: str) -> str:
    bases = _base_names(node)
    header = _extract_header(node, lines)
    dc_decs = [
        _slice_lines(lines, d.lineno, d.end_lineno or d.lineno)
        for d in node.decorator_list
        if _decorator_name(d) == "dataclass"
    ]
    if dc_decs:
        fields = _public_ann_fields(node, lines)
        prefix = "\n".join([*dc_decs, header])
        return f"{prefix}\n" + "\n".join(fields) if fields else f"{prefix} ..."
    if node.name.endswith(("Error", "Exception")) or any(
        b.endswith(("Error", "Exception")) for b in bases
    ):
        return f"{header} ..."
    if bases & _ENUM_BASES:
        members = _enum_members(node, lines)
        return f"{header}\n" + "\n".join(members) if members else f"{header} ..."
    body_parts = _public_ann_fields(node, lines) + _class_methods(
        node, lines, is_protocol="Protocol" in bases, def_mod=def_mod
    )
    return f"{header}\n" + "\n".join(body_parts) if body_parts else f"{header} ..."


def render_symbol_code(pkg: str, symbol: str) -> str:
    """Return `ast.parse`-valid Python 3.15 signature source for `pkg:symbol`."""
    if pkg not in VALID_PACKAGES:
        raise ValueError(
            f"dorm:sig: unsupported package `{pkg}` (expected {sorted(VALID_PACKAGES)})"
        )
    path, lines, nodes = resolve_symbol(pkg, symbol)
    first = nodes[0]
    if isinstance(first, ast.FunctionDef | ast.AsyncFunctionDef):
        funcs = [n for n in nodes if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
        return _render_functions(funcs, lines)
    if isinstance(first, ast.ClassDef):
        return _render_class(first, lines, def_mod=_module_name_from_path(path))
    return _slice_lines(lines, first.lineno, first.end_lineno or first.lineno)


def render_sig(_ctx: Any, region: Region) -> str:
    """Render a `<!-- dorm:sig <pkg>:<Symbol> -->` region."""
    if not region.positional:
        raise ValueError("dorm:sig requires `<pkg>:<Symbol>` argument")
    pkg, sep, symbol = region.positional[0].partition(":")
    if not sep or not pkg or not symbol:
        raise ValueError(f"dorm:sig: invalid target `{region.positional[0]}`")
    code = render_symbol_code(pkg, symbol)
    return f'```python title="signature"\n{code}\n```'
