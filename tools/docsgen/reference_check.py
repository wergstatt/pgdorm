"""Bidirectional Reference coverage checker for `__all__`, CLI, signatures, and backlinks."""

import ast
import re
from pathlib import Path

from docsgen.paths import DOCS_DIR, REPO_ROOT

PYTHON_ROOT = REPO_ROOT / "python"
REFERENCE_DIR = DOCS_DIR / "reference"
EXPORT_MODULES: tuple[str, ...] = (
    "pgdorm",
    "pgdorm.migrate",
    "pgdorm.typing",
    "pgdorm.testing",
)
CLI_PARSER_PATH = REPO_ROOT / "python" / "pgdorm" / "migrate" / "_cli" / "_parser.py"

_ANCHOR_ID_RE = re.compile(r'<a\s+id="([A-Za-z_][A-Za-z0-9_]*)"\s*></a>')
_HEADING_SYMBOL_RE = re.compile(
    r"^#{2,4}\s+`?(?P<sym>[A-Za-z_][A-Za-z0-9_]*)`?(?:\s*\([^)]*\))?\s*(?:\{#(?P<id>[^}]+)\})?$",
    re.MULTILINE,
)
_BACKLINK_RE = re.compile(r"\]\((?:\.\./)+(?:story|guide|assimilation)/")
_SIG_BLOCK_RE = re.compile(
    r'```python\s+title="signature"\n(?P<code>.*?)```',
    re.DOTALL,
)
_SIG_REGION_RE = re.compile(
    r"<!-- dorm:sig (?P<pkg>[A-Za-z0-9_.]+):(?P<sym>[A-Za-z_][A-Za-z0-9_]*) -->"
)
BUILTIN_DOC_PREFIXES: tuple[str, ...] = (
    "tuple() ->",
    "dict() ->",
    "frozendict() ->",
    "Built-in immutable sequence.",
    "Build an immutable unordered collection",
    "str(object='') -> str",
    "Enum where members are also",
)


def _module_source_path(mod_name: str) -> Path:
    rel = Path(*mod_name.split("."))
    pkg_init = PYTHON_ROOT / rel / "__init__.py"
    if pkg_init.is_file():
        return pkg_init
    mod_py = (PYTHON_ROOT / rel).with_suffix(".py")
    if mod_py.is_file():
        return mod_py
    raise FileNotFoundError(f"Module source file not found for {mod_name!r}")


def _dunder_all_value(stmt: ast.stmt) -> ast.expr | None:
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


def _parse_dunder_all(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for stmt in tree.body:
        val = _dunder_all_value(stmt)
        if isinstance(val, ast.List | ast.Tuple):
            return {
                elt.value
                for elt in val.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
    return set()


def collect_public_exports(
    modules: tuple[str, ...] = EXPORT_MODULES,
) -> dict[str, set[str]]:
    return {mod_name: _parse_dunder_all(_module_source_path(mod_name)) for mod_name in modules}


def _str_literals(expr: ast.expr) -> list[str]:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return [expr.value]
    if isinstance(expr, ast.Tuple | ast.List):
        return [
            elt.value
            for elt in expr.elts
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
        ]
    return []


def _parameter_call(ann: ast.expr | None) -> ast.Call | None:
    if not isinstance(ann, ast.Subscript) or not isinstance(ann.slice, ast.Tuple):
        return None
    for elt in ann.slice.elts[1:]:
        if (
            isinstance(elt, ast.Call)
            and isinstance(elt.func, ast.Name)
            and elt.func.id == "Parameter"
        ):
            return elt
    return None


def _collect_param_flags(param_name: str, ann: ast.expr | None, flags: set[str]) -> None:
    call = _parameter_call(ann)
    kw = {k.arg: k.value for k in call.keywords if k.arg} if call else {}
    explicit_names = _str_literals(kw["name"]) if "name" in kw else None
    if explicit_names == ["*"]:
        return
    if explicit_names is not None:
        flags.update(n for n in explicit_names if n.startswith("--"))
    else:
        flags.add(f"--{param_name.replace('_', '-')}")
    if "negative" in kw:
        flags.update(n for n in _str_literals(kw["negative"]) if n.startswith("--"))


def _kw_str(call: ast.Call, key: str) -> str | None:
    val = next((k.value for k in call.keywords if k.arg == key), None)
    return val.value if isinstance(val, ast.Constant) and isinstance(val.value, str) else None


def _collect_app_prefixes(tree: ast.Module) -> dict[str, str]:
    prefixes: dict[str, str] = {}
    for stmt in tree.body:
        if not isinstance(stmt, ast.Assign) or not isinstance(stmt.value, ast.Call):
            continue
        if not (isinstance(stmt.value.func, ast.Name) and stmt.value.func.id == "App"):
            continue
        app_name = _kw_str(stmt.value, "name") or ""
        prefix = "" if app_name == "pgdorm" else app_name
        for tgt in stmt.targets:
            if isinstance(tgt, ast.Name):
                prefixes[tgt.id] = prefix
    return prefixes


def _collect_version_flags(stmt: ast.Assign, flags: set[str]) -> None:
    if not isinstance(stmt.value, ast.Call):
        return
    for kw in stmt.value.keywords:
        if kw.arg == "version_flags":
            flags.update(f for f in _str_literals(kw.value) if f.startswith("--"))


def _collect_option_class_flags(cls_def: ast.ClassDef, flags: set[str]) -> None:
    if cls_def.name not in {"DbOptions", "AppOptions", "SqlCovOptions"}:
        return
    for body_stmt in cls_def.body:
        if isinstance(body_stmt, ast.AnnAssign) and isinstance(body_stmt.target, ast.Name):
            _collect_param_flags(body_stmt.target.id, body_stmt.annotation, flags)


def _command_prefix(dec: ast.expr, prefixes: dict[str, str]) -> str | None:
    if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
        return None
    if dec.func.attr != "command" or not isinstance(dec.func.value, ast.Name):
        return None
    return prefixes.get(dec.func.value.id)


def _collect_command_fn(
    fn_def: ast.FunctionDef,
    prefixes: dict[str, str],
    subcommands: set[str],
    flags: set[str],
) -> None:
    for dec in fn_def.decorator_list:
        prefix = _command_prefix(dec, prefixes)
        if prefix is None or not isinstance(dec, ast.Call):
            continue
        cmd_name = _kw_str(dec, "name") or fn_def.name.replace("_", "-")
        subcommands.add(f"{prefix} {cmd_name}".strip())
        for arg in (*fn_def.args.args, *fn_def.args.kwonlyargs):
            _collect_param_flags(arg.arg, arg.annotation, flags)


def collect_cli_surface(parser_path: Path = CLI_PARSER_PATH) -> tuple[set[str], set[str]]:
    """Extract CLI subcommands and `--flags` from `_parser.py` via AST."""
    if not parser_path.is_file():
        return set(), set()
    tree = ast.parse(parser_path.read_text(encoding="utf-8"), filename=str(parser_path))
    prefixes = _collect_app_prefixes(tree)
    subcommands: set[str] = set()
    flags: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            _collect_version_flags(stmt, flags)
        elif isinstance(stmt, ast.ClassDef):
            _collect_option_class_flags(stmt, flags)
        elif isinstance(stmt, ast.FunctionDef):
            _collect_command_fn(stmt, prefixes, subcommands, flags)
    return subcommands, flags


type RefDocs = tuple[tuple[str, str], ...]


def _load_reference_docs(ref_dir: Path) -> RefDocs:
    return tuple((md.name, md.read_text(encoding="utf-8")) for md in sorted(ref_dir.glob("*.md")))


def collect_reference_anchors(ref_dir: Path, *, docs: RefDocs | None = None) -> set[str]:
    loaded = docs if docs is not None else _load_reference_docs(ref_dir)
    anchors: set[str] = set()
    for _, text in loaded:
        anchors.update(_ANCHOR_ID_RE.findall(text))
        for m in _HEADING_SYMBOL_RE.finditer(text):
            anchors.add(m.group("id") or m.group("sym"))
    return anchors


def check_export_coverage(
    exports: dict[str, set[str]],
    ref_dir: Path,
    *,
    docs: RefDocs | None = None,
) -> list[str]:
    loaded = docs if docs is not None else _load_reference_docs(ref_dir)
    anchors = collect_reference_anchors(ref_dir, docs=loaded)
    all_exported = {sym for syms in exports.values() for sym in syms}
    errors: list[str] = []
    for mod_name, syms in sorted(exports.items()):
        for sym in sorted(syms - anchors):
            errors.append(f"reference: exported symbol `{mod_name}.{sym}` has no #{sym} anchor")
    for name, text in loaded:
        if name in {"index.md", "cli.md"}:
            continue
        for sym in _ANCHOR_ID_RE.findall(text):
            if sym not in all_exported:
                errors.append(f"reference/{name}: anchor #{sym} is not in any public __all__")
    return errors


def check_cli_coverage(
    subcommands: set[str],
    flags: set[str],
    ref_dir: Path,
    *,
    docs: RefDocs | None = None,
) -> list[str]:
    loaded = docs if docs is not None else _load_reference_docs(ref_dir)
    corpus = "\n".join(text for _, text in loaded)
    errors: list[str] = []
    for sub in sorted(subcommands):
        if sub not in corpus:
            errors.append(f"reference: CLI subcommand `{sub}` is not documented")
    for flag in sorted(flags):
        if flag not in corpus:
            errors.append(f"reference: CLI flag `{flag}` is not documented")
    return errors


def check_backlinks(ref_dir: Path, *, docs: RefDocs | None = None) -> list[str]:
    loaded = docs if docs is not None else _load_reference_docs(ref_dir)
    errors: list[str] = []
    for name, text in loaded:
        if name == "index.md":
            continue
        if not _BACKLINK_RE.search(text):
            errors.append(f"reference/{name}: missing backlink to a Learn/Story/Guide page")
    return errors


def check_signature_blocks(ref_dir: Path, *, docs: RefDocs | None = None) -> list[str]:
    loaded = docs if docs is not None else _load_reference_docs(ref_dir)
    errors: list[str] = []
    for name, text in loaded:
        for idx, m in enumerate(_SIG_BLOCK_RE.finditer(text), start=1):
            try:
                ast.parse(m.group("code"))
            except SyntaxError as exc:
                errors.append(
                    f"reference/{name}: signature block #{idx} invalid Python syntax: {exc.msg}"
                )
    return errors


def check_sig_region_coverage(
    exports: dict[str, set[str]],
    ref_dir: Path,
    *,
    docs: RefDocs | None = None,
) -> list[str]:
    loaded = docs if docs is not None else _load_reference_docs(ref_dir)
    extra_exports = collect_public_exports(("pgdorm.enums", "pgdorm.runtime"))
    all_sig_exports = {**extra_exports, **exports}
    covered: set[str] = set()
    errors: list[str] = []
    for name, text in loaded:
        for m in _SIG_REGION_RE.finditer(text):
            pkg, sym = m.group("pkg"), m.group("sym")
            covered.add(sym)
            if sym not in all_sig_exports.get(pkg, ()):
                errors.append(
                    f"reference/{name}: dorm:sig `{pkg}:{sym}` is not exported by `{pkg}`"
                )
    for mod_name, syms in sorted(exports.items()):
        for sym in sorted(syms - covered):
            errors.append(f"reference: exported symbol `{mod_name}.{sym}` has no `dorm:sig` region")
    return errors


def check_no_builtin_docstrings(ref_dir: Path, *, docs: RefDocs | None = None) -> list[str]:
    loaded = docs if docs is not None else _load_reference_docs(ref_dir)
    errors: list[str] = []
    for name, text in loaded:
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if any(stripped.startswith(prefix) for prefix in BUILTIN_DOC_PREFIXES):
                errors.append(
                    f"reference/{name}:{lineno}: built-in type docstring leaked into reference"
                )
    return errors


def check_reference(
    ref_dir: Path = REFERENCE_DIR,
    *,
    exports: dict[str, set[str]] | None = None,
    cli_surface: tuple[set[str], set[str]] | None = None,
) -> list[str]:
    """Run all Reference checks when `docs/reference/index.md` exists."""
    if not (ref_dir / "index.md").is_file():
        return []
    docs = _load_reference_docs(ref_dir)
    exp = exports if exports is not None else collect_public_exports()
    subs, flags = cli_surface if cli_surface is not None else collect_cli_surface()
    errors: list[str] = []
    errors += check_export_coverage(exp, ref_dir, docs=docs)
    errors += check_sig_region_coverage(exp, ref_dir, docs=docs)
    errors += check_cli_coverage(subs, flags, ref_dir, docs=docs)
    errors += check_backlinks(ref_dir, docs=docs)
    errors += check_signature_blocks(ref_dir, docs=docs)
    errors += check_no_builtin_docstrings(ref_dir, docs=docs)
    return errors
