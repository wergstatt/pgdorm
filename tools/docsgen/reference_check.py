"""Bidirectional Reference coverage checker for `__all__`, CLI, signatures, and backlinks."""

import ast
import re
from pathlib import Path

from docsgen.paths import DOCS_DIR, REPO_ROOT
from docsgen.regions import expand_build_time_regions

PYTHON_ROOT = REPO_ROOT / "python"
REFERENCE_DIR = DOCS_DIR / "reference"
EXPORT_MODULES: tuple[str, ...] = (
    "pgdorm",
    "pgdorm.errors",
    "pgdorm.fn",
    "pgdorm.types",
    "pgdorm.migrate",
    "pgdorm.typing",
    "pgdorm.testing",
)
CLI_PARSER_PATH = REPO_ROOT / "python" / "pgdorm" / "migrate" / "_cli" / "_typer_app.py"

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


def _collect_typer_subapps(tree: ast.Module) -> dict[str, str]:
    """Map Typer app variable names to their subcommand prefix via `add_typer(...)` calls."""
    prefixes: dict[str, str] = {"APP": ""}
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_typer"
            and node.args
            and isinstance(node.args[0], ast.Name)
        ):
            continue
        sub_var = node.args[0].id
        sub_name = next(
            (
                kw.value.value
                for kw in node.keywords
                if kw.arg == "name"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ),
            None,
        )
        if sub_name is not None:
            prefixes[sub_var] = sub_name
    return prefixes


def _extract_typer_command_name(
    dec: ast.expr, fn_name: str, prefixes: dict[str, str]
) -> str | None:
    if not (
        isinstance(dec, ast.Call)
        and isinstance(dec.func, ast.Attribute)
        and dec.func.attr == "command"
        and isinstance(dec.func.value, ast.Name)
        and dec.func.value.id in prefixes
    ):
        return None
    prefix = prefixes[dec.func.value.id]
    explicit: str | None = None
    if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
        explicit = dec.args[0].value
    else:
        for kw in dec.keywords:
            if (
                kw.arg == "name"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ):
                explicit = kw.value.value
                break
    leaf = explicit if explicit is not None else fn_name.replace("_", "-")
    return f"{prefix} {leaf}".strip()


def _extract_typer_option_flags(node: ast.Call, flags: set[str]) -> None:
    fn = node.func
    is_option = (isinstance(fn, ast.Attribute) and fn.attr == "Option") or (
        isinstance(fn, ast.Name) and fn.id == "Option"
    )
    if not is_option:
        return
    for arg in node.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            for tok in arg.value.split("/"):
                if tok.startswith("--"):
                    flags.add(tok)


def collect_cli_surface(parser_path: Path = CLI_PARSER_PATH) -> tuple[set[str], set[str]]:
    """Extract CLI subcommands and `--flags` from `_typer_app.py` via pure AST."""
    if not parser_path.is_file():
        return set(), set()
    tree = ast.parse(parser_path.read_text(encoding="utf-8"), filename=str(parser_path))
    prefixes = _collect_typer_subapps(tree)
    subcommands: set[str] = set()
    flags: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for dec in node.decorator_list:
                if full := _extract_typer_command_name(dec, node.name, prefixes):
                    subcommands.add(full)
        elif isinstance(node, ast.Call):
            _extract_typer_option_flags(node, flags)
    return subcommands, flags


type RefDocs = tuple[tuple[str, str], ...]


def _load_reference_docs(ref_dir: Path) -> RefDocs:
    return tuple(
        (md.name, expand_build_time_regions(md, md.read_text(encoding="utf-8")))
        for md in sorted(ref_dir.glob("*.md"))
    )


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
