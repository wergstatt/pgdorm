"""Python 3.14/3.15 AST extractor for symbols, imports, closures, ORM tables, and doc anchors."""

import ast
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._extract._py_orm import PyExtractEnv, qual_key
from pgdorm.codegraph._extract._py_semantics import (
    _attr_dotted,
    _is_type_checking_if,
    _resolve_dotted,
    collect_annotation_roots,
    collect_runtime_name_roots,
)
from pgdorm.codegraph._extract._py_walk import (
    ImportCtx,
    PyModuleAcc,
    emit_module_var,
    emit_type_refs,
    extract_class_def,
    extract_fn_and_nested,
    process_dynamic_import_stmt,
    process_import_stmt,
)
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    ExtractionResult,
    LanguageKind,
    NodeKind,
    make_file_record,
    make_file_symbol,
)

_DOC_ANCHOR_RE = re.compile(r"#\s*---\s*doc:([A-Za-z0-9_.-]+)\s*---")
_PYPROJECT_ROOT_KEYS: tuple[tuple[str, ...], ...] = (
    ("tool", "pyright", "extraPaths"),
    ("tool", "ruff", "src"),
    ("tool", "ty", "environment", "extra-paths"),
    ("tool", "pytest", "ini_options", "pythonpath"),
    ("tool", "setuptools", "packages", "find", "where"),
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PythonFileDetails:
    result: ExtractionResult
    module_name: str
    aliases: dict[str, str]
    reexports: dict[str, str]
    star_imports: tuple[str, ...]
    exported_names: frozenset[str]
    class_bases: dict[str, tuple[str, ...]]
    class_schema_override: dict[str, str]
    class_is_abstract: frozenset[str]
    doc_anchors: tuple[tuple[str, int, str], ...]
    fixtures: dict[str, str]


def _dig_toml(data: dict[str, object], *keys: str) -> object:
    cur: object = data
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def _append_str_list(val: object, roots: list[str]) -> None:
    if not isinstance(val, list):
        return
    for item in val:
        if isinstance(item, str) and item.strip():
            roots.append(item.strip().strip("/"))


def _read_pyproject_roots(pyproject: Path) -> list[str]:
    if not pyproject.is_file():
        return []
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except OSError, tomllib.TOMLDecodeError:
        return []
    roots: list[str] = []
    hatch_pkgs = _dig_toml(data, "tool", "hatch", "build", "targets", "wheel", "packages")
    if isinstance(hatch_pkgs, list):
        for pkg in hatch_pkgs:
            if isinstance(pkg, str) and "/" in pkg.strip("/"):
                roots.append(pkg.strip("/").split("/", maxsplit=1)[0])
    for path_keys in _PYPROJECT_ROOT_KEYS:
        _append_str_list(_dig_toml(data, *path_keys), roots)
    return roots


def detect_python_roots(root: Path) -> tuple[str, ...]:
    root_path = Path(root)
    roots = _read_pyproject_roots(root_path / "pyproject.toml")
    if (root_path / "python").is_dir():
        roots.append("python")
    if (root_path / "tools").is_dir():
        roots.append("tools")
    return tuple(dict.fromkeys(roots))


def module_name_for_path(file_path: str, root_names: Sequence[str] = ()) -> str:
    norm = file_path.replace("\\", "/").lstrip("./")
    for root in root_names:
        prefix = f"{root.strip('/')}/"
        if norm.startswith(prefix):
            norm = norm[len(prefix) :]
            break
    if norm == "__init__.py":
        return ""
    if norm.endswith("/__init__.py"):
        norm = norm[: -len("/__init__.py")]
    elif norm.endswith(".py"):
        norm = norm[:-3]
    elif norm.endswith(".pyi"):
        norm = norm[:-4]
    return norm.replace("/", ".")


def _extract_all_list(tree: ast.Module) -> frozenset[str] | None:
    found: frozenset[str] | None = None
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id == "__all__"
            and isinstance(stmt.value, (ast.List, ast.Tuple, ast.Set))
        ):
            found = frozenset(
                elt.value
                for elt in stmt.value.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            )
    return found


def _scan_doc_anchors(
    source: str,
    symbols: list[ExtractedSymbol],
    file_key: str,
) -> tuple[tuple[str, int, str], ...]:
    anchors: list[tuple[str, int, str]] = []
    non_file = [s for s in symbols if s.kind_id != int(NodeKind.FILE)]
    for lineno, line in enumerate(source.splitlines(), start=1):
        m = _DOC_ANCHOR_RE.search(line)
        if m is None:
            continue
        enclosing = file_key
        best_span = 10**9
        for sym in non_file:
            if (
                sym.start_line <= lineno <= sym.end_line
                and (sym.end_line - sym.start_line) < best_span
            ):
                best_span = sym.end_line - sym.start_line
                enclosing = sym.symbol_key
        anchors.append((m.group(1), lineno, enclosing))
    return tuple(anchors)


def _extract_aliased_target(
    value: ast.expr | None,
    aliases: Mapping[str, str],
    local_symbols: Mapping[str, str],
) -> str | None:
    if not isinstance(value, ast.Call) or not value.args:
        return None
    dotted = _attr_dotted(value.func)
    if dotted is None or dotted.rsplit(".", maxsplit=1)[-1] != "aliased":
        return None
    arg_d = _attr_dotted(value.args[0])
    if arg_d is None:
        return None
    if "." not in arg_d and arg_d in local_symbols:
        return local_symbols[arg_d]
    return f"py:{_resolve_dotted(arg_d, aliases)}"


def _record_local_assign(
    name: str,
    value: ast.expr | None,
    mod_name: str,
    local_symbols: dict[str, str],
    str_consts: dict[str, str],
    table_aliases: dict[str, str],
    aliases: Mapping[str, str],
) -> None:
    local_symbols[name] = qual_key(mod_name, name)[1]
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        str_consts[name] = value.value
    elif (tkey := _extract_aliased_target(value, aliases, local_symbols)) is not None:
        table_aliases[name] = tkey


def _scan_top_locals(
    tree: ast.Module,
    mod_name: str,
    aliases: Mapping[str, str],
) -> tuple[dict[str, str], set[str], dict[str, str], dict[str, str]]:
    local_symbols: dict[str, str] = {}
    local_classes: set[str] = set()
    str_consts: dict[str, str] = {}
    table_aliases: dict[str, str] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local_symbols[stmt.name] = qual_key(mod_name, stmt.name)[1]
        elif isinstance(stmt, ast.ClassDef):
            local_symbols[stmt.name] = qual_key(mod_name, stmt.name)[1]
            local_classes.add(stmt.name)
        elif isinstance(stmt, ast.TypeAlias):
            local_symbols[stmt.name.id] = qual_key(mod_name, stmt.name.id)[1]
        elif (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id != "__all__"
        ):
            _record_local_assign(
                stmt.targets[0].id,
                stmt.value,
                mod_name,
                local_symbols,
                str_consts,
                table_aliases,
                aliases,
            )
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            _record_local_assign(
                stmt.target.id,
                stmt.value,
                mod_name,
                local_symbols,
                str_consts,
                table_aliases,
                aliases,
            )
    return local_symbols, local_classes, str_consts, table_aliases


def _collect_top_imports(
    tree: ast.Module,
    *,
    file_path: str,
    mod_name: str,
    file_key: str,
    edges: list[ExtractedEdge],
) -> tuple[dict[str, str], dict[str, str], list[str]]:
    aliases: dict[str, str] = {}
    reexports: dict[str, str] = {}
    star_imports: list[str] = []
    is_init = file_path.endswith("__init__.py")
    type_only_names = collect_annotation_roots(tree) - collect_runtime_name_roots(tree)
    main_ctx = ImportCtx(
        file_path=file_path,
        module_name=mod_name,
        is_init=is_init,
        source_key=file_key,
        aliases=aliases,
        reexports=reexports,
        star_imports=star_imports,
        edges=edges,
        type_only_names=type_only_names,
    )
    tc_ctx = ImportCtx(
        file_path=file_path,
        module_name=mod_name,
        is_init=is_init,
        source_key=file_key,
        aliases=aliases,
        reexports=None,
        star_imports=None,
        edges=edges,
        force_type_only=True,
    )
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            process_import_stmt(stmt, main_ctx)
        elif _is_type_checking_if(stmt) and isinstance(stmt, ast.If):
            for sub in stmt.body:
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    process_import_stmt(sub, tc_ctx)
        else:
            process_dynamic_import_stmt(stmt, main_ctx)
    return aliases, reexports, star_imports


def _emit_type_alias(stmt: ast.TypeAlias, *, acc: PyModuleAcc, aliases: dict[str, str]) -> None:
    tname = stmt.name.id
    qname, sk = qual_key(acc.env.module_name, tname)
    if not tname.startswith("_"):
        acc.exported_auto.add(tname)
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.env.file_path,
            symbol_key=sk,
            kind_id=int(NodeKind.TYPE_ALIAS),
            language_id=int(LanguageKind.PYTHON),
            name=tname,
            qualified_name=qname,
            signature=ast.unparse(stmt),
            start_line=stmt.lineno,
            end_line=stmt.end_lineno or stmt.lineno,
            is_exported=not tname.startswith("_"),
        )
    )
    acc.edges.append(
        ExtractedEdge(
            file_path=acc.env.file_path,
            source_key=acc.file_key,
            target_key=sk,
            kind_id=int(EdgeKind.CONTAINS),
            line=stmt.lineno,
        )
    )
    emit_type_refs([stmt.value], acc=acc, source_key=sk, aliases=aliases)


def _walk_top_defs(tree: ast.Module, *, acc: PyModuleAcc, aliases: dict[str, str]) -> None:
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            extract_class_def(stmt, acc=acc, aliases=aliases)
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            extract_fn_and_nested(
                stmt,
                acc=acc,
                parent_key=acc.file_key,
                prefix_parts=(),
                is_method=False,
                is_nested=False,
                parent_aliases=aliases,
            )
        elif isinstance(stmt, ast.TypeAlias):
            _emit_type_alias(stmt, acc=acc, aliases=aliases)
        elif (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id != "__all__"
        ):
            emit_module_var(stmt.targets[0].id, stmt, stmt.value, acc=acc)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            emit_module_var(stmt.target.id, stmt, stmt.value, acc=acc)


def extract_python_details(
    file_path: str,
    source: str,
    *,
    root_names: Sequence[str] = (),
    module_name: str | None = None,
    mtime_ns: int = 0,
) -> PythonFileDetails:
    mod_name = module_name_for_path(file_path, root_names) if module_name is None else module_name
    file_rec = make_file_record(file_path, int(LanguageKind.PYTHON), source, mtime_ns=mtime_ns)
    file_sym = make_file_symbol(file_path, int(LanguageKind.PYTHON), source)

    try:
        tree = ast.parse(source, filename=file_path)
    except SyntaxError, ValueError:
        return PythonFileDetails(
            result=ExtractionResult(files=(file_rec,), symbols=(file_sym,), edges=()),
            module_name=mod_name,
            aliases={},
            reexports={},
            star_imports=(),
            exported_names=frozenset(),
            class_bases={},
            class_schema_override={},
            class_is_abstract=frozenset(),
            doc_anchors=(),
            fixtures={},
        )

    edges: list[ExtractedEdge] = []
    aliases, reexports, star_imports = _collect_top_imports(
        tree, file_path=file_path, mod_name=mod_name, file_key=file_sym.symbol_key, edges=edges
    )
    local_symbols, local_classes, str_consts, table_aliases = _scan_top_locals(
        tree, mod_name, aliases
    )
    base_schemas: dict[str, str] = {}
    env = PyExtractEnv(
        file_path=file_path,
        module_name=mod_name,
        aliases=aliases,
        local_symbols=local_symbols,
        local_tables=set(),
        local_classes=local_classes,
        str_consts=str_consts,
        table_bases=set(),
        base_schemas=base_schemas,
        table_aliases=table_aliases,
    )
    acc = PyModuleAcc(
        env=env,
        file_key=file_sym.symbol_key,
        symbols=[file_sym],
        edges=edges,
        base_schemas=base_schemas,
    )
    _walk_top_defs(tree, acc=acc, aliases=aliases)

    explicit_all = _extract_all_list(tree)
    final_exports = explicit_all if explicit_all is not None else frozenset(acc.exported_auto)
    doc_anchors = _scan_doc_anchors(source, acc.symbols, file_sym.symbol_key)
    return PythonFileDetails(
        result=ExtractionResult(
            files=(file_rec,), symbols=tuple(acc.symbols), edges=tuple(acc.edges)
        ),
        module_name=mod_name,
        aliases=aliases,
        reexports=reexports,
        star_imports=tuple(star_imports),
        exported_names=final_exports,
        class_bases=acc.class_bases,
        class_schema_override=acc.class_schema_override,
        class_is_abstract=frozenset(acc.class_is_abstract),
        doc_anchors=doc_anchors,
        fixtures=acc.fixtures,
    )


def extract_python_file(
    file_path: str,
    source: str,
    *,
    root_names: Sequence[str] = (),
    module_name: str | None = None,
    mtime_ns: int = 0,
) -> ExtractionResult:
    return extract_python_details(
        file_path,
        source,
        root_names=root_names,
        module_name=module_name,
        mtime_ns=mtime_ns,
    ).result
