"""Pure-AST lint rule definitions and helpers for `tools/repo_lint.py`."""

import ast
import io
import re
import tokenize
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Strict allowlist of external binaries permitted in static subprocess invocations.
ALLOWED_BINARIES: frozenset[str] = frozenset(
    {
        "git",
        "jj",
        "uv",
        "cargo",
        "rustc",
        "ty",
        "griffe",
        "glab",
        "dot",
        "tred",
        "openssl",
        "ps",
        "sysctl",
    }
)
BANNED_BINARIES: frozenset[str] = frozenset({"docker", "psql"})
PSQL_SUBPROCESS_ALLOWLIST: frozenset[str] = frozenset(
    {
        "tests/test_support/onboarding.py",
        "tests/unit/docs/test_doc_guide_snippets.py",
    }
)
# Verbatim doc snippets illustrating user-facing SQL execution (not brownfield test fixtures).
SQL_DEDENT_ALLOWLIST: frozenset[str] = frozenset({"tests/unit/docs/test_doc_guide_snippets.py"})
# Explicit JSON / metaclass / dunder boundary files permitted to subscript dicts by string literal.
STR_SUBSCRIPT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "_models.py",
        "_view_deps.py",
        "_trace.py",
        "_meta.py",
        "_table_builder.py",
        "_function.py",
        "_from_pg.py",
    }
)
# Core `bench/` files checked by `ty`; third-party ORM adapters (e.g. sqlmodel) are excluded.
CORE_BENCH_FILES: frozenset[str] = frozenset(
    {
        "bench/check.py",
        "bench/footprint.py",
        "bench/footprint_contenders.py",
        "bench/run.py",
        "bench/worker.py",
        "bench/worker_stay.py",
        "bench/worker_tradeoffs.py",
        "bench/worker_workflows.py",
        "bench/profile.py",
        "bench/proxy.py",
        "bench/base.py",
        "bench/dataset.py",
        "bench/stay_graph.py",
        "bench/metrics.py",
        "bench/server_counters.py",
        "bench/adapters/pgdorm_adapter.py",
        "bench/adapters/stay_pgdorm.py",
        "bench/adapters/workflow_pgdorm.py",
    }
)

_SQL_DEDENT_WRAPPERS: frozenset[str] = frozenset({"clean_sql", "dedent"})
_SQL_START_RE = re.compile(
    r"^\s*(?:--[^\n]*\n\s*)*(?:CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|SELECT|WITH|"
    r"TRUNCATE|GRANT|REVOKE|COMMENT\s+ON|DO\s+\$|SET\s+)\b",
    re.IGNORECASE,
)
_MOCK_MODULES: frozenset[str] = frozenset({"unittest.mock", "mock", "pytest_mock"})
_SUBPROCESS_FUNCS: frozenset[str] = frozenset(
    {"run", "Popen", "call", "check_call", "check_output"}
)
_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\b")
_TYPING_BOUNDARY_RE = re.compile(r"#\s*typing-boundary:\s*\S+")
_RAW_SQL_ATTRS: frozenset[str] = frozenset({"query_raw", "execute_raw", "compile_raw"})
_DDL_PREFIXES: tuple[str, ...] = ("CREATE ", "ALTER ", "DROP ", "GRANT ", "ANALYZE ")
_ALLOWED_TYPED_DICTS: frozenset[tuple[str, str]] = frozenset(
    {("python/pgdorm/runtime/_trace.py", "RawPlanNodeDict")}
)
_ALLOWED_TYPED_DICT_FILES: frozenset[str] = frozenset({rel for rel, _ in _ALLOWED_TYPED_DICTS})


@dataclass(frozen=True, kw_only=True, slots=True)
class LintIssue:
    rule: str
    path: str
    line: int
    message: str

    def format(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.message}"


@dataclass(frozen=True, kw_only=True, slots=True)
class LintReport:
    file_count: int
    issues: tuple[LintIssue, ...]
    typing_cast_count: int = 0

    def errors_for(self, *rules: str) -> list[str]:
        wanted = frozenset(rules)
        return [i.format() for i in self.issues if i.rule in wanted]


@dataclass(frozen=True, kw_only=True, slots=True)
class LintLimits:
    ffi_call_arity: int = 8
    typing_casts: int = 15


def load_lint_limits(root: Path = REPO_ROOT) -> LintLimits:
    budget_path = root / "tools" / "archmap" / "budget.toml"
    if not budget_path.is_file():
        return LintLimits()
    data = tomllib.loads(budget_path.read_text(encoding="utf-8"))
    lim = data.get("limits", {})
    return LintLimits(
        ffi_call_arity=int(lim.get("ffi_call_arity", 8)),
        typing_casts=int(lim.get("typing_casts", 15)),
    )


def has_typing_boundary_comment(lines: list[str], lineno: int) -> bool:
    window = [lines[lineno - 1]]
    prev = lineno - 2
    while prev >= 0 and not lines[prev].strip():
        prev -= 1
    if prev >= 0:
        window.append(lines[prev])
    return any(_TYPING_BOUNDARY_RE.search(line) for line in window)


def is_dataclass_class(node: ast.ClassDef) -> ast.AST | None:
    for dec in node.decorator_list:
        is_dc = (isinstance(dec, ast.Name) and dec.id == "dataclass") or (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Name)
            and dec.func.id == "dataclass"
        )
        if is_dc:
            return dec
    return None


def _extract_static_exe(node: ast.expr) -> str | None:
    first = node.elts[0] if isinstance(node, (ast.List, ast.Tuple)) and node.elts else node
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if (
        isinstance(first, ast.Attribute)
        and isinstance(first.value, ast.Name)
        and first.value.id == "sys"
        and first.attr == "executable"
    ):
        return "sys.executable"
    return None


def _is_subprocess_call(node: ast.Call) -> ast.expr | None:
    func = node.func
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "subprocess"
        and func.attr in _SUBPROCESS_FUNCS
        and node.args
    ):
        return node.args[0]
    if isinstance(func, ast.Attribute) and func.attr == "create_subprocess_exec" and node.args:
        return node.args[0]
    return None


def check_subprocess(node: ast.Call, rel: str, out: list[LintIssue]) -> None:
    cmd_arg = _is_subprocess_call(node)
    if cmd_arg is None:
        return
    exe = _extract_static_exe(cmd_arg)
    if exe is None or exe == "sys.executable":
        return
    base = Path(exe).name
    if base == "psql" and rel in PSQL_SUBPROCESS_ALLOWLIST:
        return
    if base in BANNED_BINARIES:
        out.append(
            LintIssue(
                rule="subprocess-binary",
                path=rel,
                line=node.lineno,
                message=f"banned subprocess binary {base!r}",
            )
        )
        return
    if base not in ALLOWED_BINARIES:
        out.append(
            LintIssue(
                rule="subprocess-binary",
                path=rel,
                line=node.lineno,
                message=(
                    f"unapproved subprocess binary {base!r} (allowed: {sorted(ALLOWED_BINARIES)})"
                ),
            )
        )


def _is_mock_module(name: str | None) -> bool:
    return bool(name) and (name in _MOCK_MODULES or str(name).startswith("unittest.mock."))


def _check_future_annotations(node: ast.ImportFrom, rel: str, out: list[LintIssue]) -> None:
    if node.module == "__future__" and any(a.name == "annotations" for a in node.names):
        out.append(
            LintIssue(
                rule="future-annotations",
                path=rel,
                line=node.lineno,
                message="`from __future__ import annotations` is forbidden (PEP 649)",
            )
        )


def _check_mock_import(node: ast.Import | ast.ImportFrom, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("tests/"):
        return
    if isinstance(node, ast.ImportFrom):
        if _is_mock_module(node.module) or (
            node.module == "unittest" and any(a.name == "mock" for a in node.names)
        ):
            out.append(
                LintIssue(
                    rule="no-mocking",
                    path=rel,
                    line=node.lineno,
                    message=f"mocking ({node.module}) is forbidden in tests/",
                )
            )
        return
    for alias in node.names:
        if _is_mock_module(alias.name):
            out.append(
                LintIssue(
                    rule="no-mocking",
                    path=rel,
                    line=node.lineno,
                    message=f"mocking ({alias.name}) is forbidden in tests/",
                )
            )


def check_imports(node: ast.Import | ast.ImportFrom, rel: str, out: list[LintIssue]) -> None:
    if isinstance(node, ast.ImportFrom):
        _check_future_annotations(node, rel, out)
    _check_mock_import(node, rel, out)


def check_type_checking_guard(node: ast.If, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("python/pgdorm/"):
        return
    test = node.test
    is_tc = (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )
    if is_tc:
        out.append(
            LintIssue(
                rule="type-checking-guard",
                path=rel,
                line=node.lineno,
                message="`if TYPE_CHECKING:` is forbidden in python/pgdorm/",
            )
        )


def check_type_ignore_comments(text: str, rel: str, out: list[LintIssue]) -> None:
    if (rel.startswith("bench/") and rel not in CORE_BENCH_FILES) or "ignore" not in text:
        return
    seen_lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type != tokenize.COMMENT:
            continue
        lineno = tok.start[0]
        if lineno not in seen_lines and _TYPE_IGNORE_RE.search(tok.string):
            seen_lines.add(lineno)
            out.append(
                LintIssue(
                    rule="type-ignore",
                    path=rel,
                    line=lineno,
                    message="use `# ty: ignore[...]` instead of `# type: ignore`",
                )
            )


def _is_literal_annotation(node: ast.Subscript) -> bool:
    if isinstance(node.value, ast.Name) and node.value.id == "Literal":
        return True
    return isinstance(node.value, ast.Attribute) and node.value.attr == "Literal"


def check_str_subscript(node: ast.Subscript, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("python/pgdorm/") or Path(rel).name in STR_SUBSCRIPT_ALLOWLIST:
        return
    if _is_literal_annotation(node):
        return
    if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        out.append(
            LintIssue(
                rule="str-subscript",
                path=rel,
                line=node.lineno,
                message=(
                    f"string-literal dict subscript `[{node.slice.value!r}]` is "
                    "forbidden inside python/pgdorm/ (use a frozen slotted @dataclass instead)"
                ),
            )
        )


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _docstring_nodes(tree: ast.AST) -> set[ast.AST]:
    docs: set[ast.AST] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            docs.add(node.body[0].value)
    return docs


def _string_literal_text(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{expr}"
            for v in node.values
        )
    return None


def _has_shared_leading_indent(text: str) -> bool:
    if "\n" not in text:
        return False
    non_empty = [ln for ln in text.splitlines() if ln.strip()]
    if not non_empty:
        return False
    return min(len(ln) - len(ln.lstrip(" \t")) for ln in non_empty) > 0


def _is_dedent_wrapped(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    cur = parents.get(node)
    while isinstance(cur, ast.BinOp):
        cur = parents.get(cur)
    return isinstance(cur, ast.Call) and _call_name(cur.func) in _SQL_DEDENT_WRAPPERS


def check_indented_sql(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("tests/") or rel in SQL_DEDENT_ALLOWLIST:
        return
    docs = _docstring_nodes(tree)
    parents: dict[ast.AST, ast.AST] | None = None
    for node in ast.walk(tree):
        if node in docs:
            continue
        text = _string_literal_text(node)
        if text is None or not _has_shared_leading_indent(text) or not _SQL_START_RE.match(text):
            continue
        if parents is None:
            parents = {
                child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
            }
        if isinstance(node, ast.Constant) and isinstance(parents.get(node), ast.JoinedStr):
            continue
        if not _is_dedent_wrapped(node, parents):
            out.append(
                LintIssue(
                    rule="indented-sql",
                    path=rel,
                    line=getattr(node, "lineno", 1),
                    message=(
                        "leading-indented multi-line SQL fixture string must be wrapped "
                        "in `clean_sql(...)` or `dedent(...)`"
                    ),
                )
            )


def _check_dataclass_options(
    node: ast.ClassDef, dec: ast.AST, rel: str, out: list[LintIssue]
) -> None:
    kws = (
        {
            kw.arg: isinstance(kw.value, ast.Constant) and kw.value.value is True
            for kw in dec.keywords
        }
        if isinstance(dec, ast.Call)
        else {}
    )
    missing = [k for k in ("frozen", "kw_only", "slots") if not kws.get(k, False)]
    if missing:
        out.append(
            LintIssue(
                rule="dataclass-options",
                path=rel,
                line=node.lineno,
                message=(
                    f"{node.name} missing {missing} (set frozen=True, kw_only=True, slots=True)"
                ),
            )
        )


def _count_self_kwargs(call: ast.Call) -> int:
    total = 0
    for kw in call.keywords:
        if kw.arg is None:
            continue
        if any(
            isinstance(sub, ast.Attribute)
            and isinstance(sub.value, ast.Name)
            and sub.value.id == "self"
            for sub in ast.walk(kw.value)
        ):
            total += 1
    return total


def _check_dataclass_replace(cls_node: ast.ClassDef, rel: str, out: list[LintIssue]) -> None:
    for item in cls_node.body:
        if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(item):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == cls_node.name
            ):
                continue
            self_kwargs = _count_self_kwargs(node)
            if self_kwargs >= 4:
                out.append(
                    LintIssue(
                        rule="dataclass-replace",
                        path=rel,
                        line=node.lineno,
                        message=(
                            f"{cls_node.name}.{item.name} copies {self_kwargs} self.* fields "
                            "(use dataclasses.replace)"
                        ),
                    )
                )


def check_dataclass_rules(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith(("python/pgdorm/", "tools/", "bench/")):
        return
    check_replace = rel.startswith("python/pgdorm/")
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        dec = is_dataclass_class(node)
        if dec is None:
            continue
        _check_dataclass_options(node, dec, rel, out)
        if check_replace:
            _check_dataclass_replace(node, rel, out)


def _check_raw_sql_node(
    node: ast.AST,
    rel: str,
    *,
    in_pkg: bool,
    in_ddl_pkg: bool,
    in_tests: bool,
    out: list[LintIssue],
) -> None:
    if isinstance(node, ast.Attribute):
        if in_pkg and node.attr in _RAW_SQL_ATTRS:
            out.append(
                LintIssue(
                    rule="raw-sql-ast",
                    path=rel,
                    line=node.lineno,
                    message=f"forbidden raw SQL attribute `.{node.attr}`",
                )
            )
        elif in_tests and node.attr == "_execute_ddl":
            out.append(
                LintIssue(
                    rule="raw-sql-ast",
                    path=rel,
                    line=node.lineno,
                    message="tests must use typed `pg.apply_ddl(...)`, not `._execute_ddl`",
                )
            )
        return
    if in_ddl_pkg and isinstance(node, ast.Constant) and isinstance(node.value, str):
        val = node.value.lstrip()
        if val.startswith(_DDL_PREFIXES):
            out.append(
                LintIssue(
                    rule="raw-sql-ast",
                    path=rel,
                    line=node.lineno,
                    message=f"raw DDL SQL string in Python ({val[:32]!r})",
                )
            )


def check_raw_sql_ast(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    in_pkg = rel.startswith("python/pgdorm/")
    in_ddl_pkg = rel.startswith(("python/pgdorm/migrate/", "python/pgdorm/runtime/"))
    in_tests = rel.startswith("tests/")
    if not (in_pkg or in_tests):
        return
    for node in ast.walk(tree):
        _check_raw_sql_node(
            node, rel, in_pkg=in_pkg, in_ddl_pkg=in_ddl_pkg, in_tests=in_tests, out=out
        )


def check_cli_no_getattr(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("python/pgdorm/migrate/_cli/"):
        return
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
        ):
            continue
        first = node.args[0] if node.args else None
        is_loader = (
            isinstance(first, ast.Call)
            and isinstance(first.func, ast.Attribute)
            and first.func.attr == "import_module"
        )
        if not is_loader:
            out.append(
                LintIssue(
                    rule="cli-no-getattr",
                    path=rel,
                    line=node.lineno,
                    message=f"untyped getattr in migrate/_cli ({ast.unparse(node)})",
                )
            )


def _collect_ffi_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "pgdorm._pgdorm":
            names.update(alias.asname or alias.name for alias in node.names)
    return names


def _is_ffi_func_src(func_src: str, ffi_names: set[str]) -> bool:
    root_name = func_src.split(".", 1)[0]
    return (
        root_name in ffi_names
        or "Rust" in func_src
        or "_pgdorm" in func_src
        or "._rust." in func_src
    )


def check_ffi_arity(tree: ast.AST, rel: str, max_arity: int, out: list[LintIssue]) -> None:
    if not rel.startswith("python/pgdorm/"):
        return
    ffi_names = _collect_ffi_names(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        arity = len(node.args) + len(node.keywords)
        if arity <= max_arity:
            continue
        func_src = ast.unparse(node.func)
        if _is_ffi_func_src(func_src, ffi_names):
            out.append(
                LintIssue(
                    rule="ffi-arity",
                    path=rel,
                    line=node.lineno,
                    message=f"FFI call {func_src} has {arity} args+kwargs (cap: <= {max_arity})",
                )
            )


def check_redundant_asyncio_mark(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("tests/"):
        return
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "asyncio"
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "mark"
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "pytest"
        ):
            out.append(
                LintIssue(
                    rule="redundant-asyncio-mark",
                    path=rel,
                    line=node.lineno,
                    message="remove redundant `pytest.mark.asyncio` (asyncio_mode = 'auto')",
                )
            )


def _record_typing_from(
    node: ast.ImportFrom, cast_aliases: set[str], any_aliases: set[str]
) -> None:
    for alias in node.names:
        bound = alias.asname or alias.name
        if alias.name == "cast":
            cast_aliases.add(bound)
        elif alias.name == "Any":
            any_aliases.add(bound)


def collect_typing_aliases(tree: ast.AST) -> tuple[set[str], set[str], set[str]]:
    cast_aliases: set[str] = set()
    any_aliases: set[str] = set()
    typing_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "typing":
            _record_typing_from(node, cast_aliases, any_aliases)
        elif isinstance(node, ast.Import):
            typing_aliases.update(a.asname or a.name for a in node.names if a.name == "typing")
    return cast_aliases, any_aliases, typing_aliases


def is_typing_cast_call(node: ast.Call, cast_aliases: set[str], typing_aliases: set[str]) -> bool:
    if isinstance(node.func, ast.Name) and node.func.id in cast_aliases:
        return True
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "cast"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in typing_aliases
    )


def is_typing_any_ref(
    node: ast.Name | ast.Attribute, any_aliases: set[str], typing_aliases: set[str]
) -> bool:
    if isinstance(node, ast.Name) and node.id in any_aliases:
        return True
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "Any"
        and isinstance(node.value, ast.Name)
        and node.value.id in typing_aliases
    )


def check_typing_boundaries(tree: ast.AST, lines: list[str], rel: str, out: list[LintIssue]) -> int:
    if not rel.startswith("python/pgdorm/"):
        return 0
    cast_aliases, any_aliases, typing_aliases = collect_typing_aliases(tree)
    if not (cast_aliases or any_aliases or typing_aliases):
        return 0

    casts = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and is_typing_cast_call(node, cast_aliases, typing_aliases):
            casts += 1
            if not has_typing_boundary_comment(lines, node.lineno):
                out.append(
                    LintIssue(
                        rule="typing-boundary-cast",
                        path=rel,
                        line=node.lineno,
                        message="typing.cast(...) requires `# typing-boundary: <reason>`",
                    )
                )
        elif (
            isinstance(node, (ast.Name, ast.Attribute))
            and is_typing_any_ref(node, any_aliases, typing_aliases)
            and not has_typing_boundary_comment(lines, node.lineno)
        ):
            out.append(
                LintIssue(
                    rule="typing-boundary-any",
                    path=rel,
                    line=node.lineno,
                    message="typing.Any requires `# typing-boundary: <reason>`",
                )
            )
    return casts


def _is_typed_dict_expr(expr: ast.expr) -> bool:
    return (isinstance(expr, ast.Name) and expr.id == "TypedDict") or (
        isinstance(expr, ast.Attribute) and expr.attr == "TypedDict"
    )


def _check_typed_dict_assign(node: ast.Assign, rel: str, out: list[LintIssue]) -> None:
    if not (isinstance(node.value, ast.Call) and _is_typed_dict_expr(node.value.func)):
        return
    for tgt in node.targets:
        name = tgt.id if isinstance(tgt, ast.Name) else "<expr>"
        if (rel, name) not in _ALLOWED_TYPED_DICTS:
            out.append(
                LintIssue(
                    rule="no-internal-typed-dict",
                    path=rel,
                    line=node.lineno,
                    message=f"{name} = TypedDict(...) is forbidden in python/pgdorm/",
                )
            )


def _check_typed_dict_stmt(node: ast.stmt, rel: str, out: list[LintIssue]) -> None:
    if (
        isinstance(node, ast.ImportFrom)
        and node.module == "typing"
        and any(a.name == "TypedDict" for a in node.names)
        and rel not in _ALLOWED_TYPED_DICT_FILES
    ):
        out.append(
            LintIssue(
                rule="no-internal-typed-dict",
                path=rel,
                line=node.lineno,
                message="import TypedDict is forbidden outside explicit JSON boundaries",
            )
        )
    elif (
        isinstance(node, ast.ClassDef)
        and any(_is_typed_dict_expr(b) for b in node.bases)
        and (rel, node.name) not in _ALLOWED_TYPED_DICTS
    ):
        out.append(
            LintIssue(
                rule="no-internal-typed-dict",
                path=rel,
                line=node.lineno,
                message=f"class {node.name}(TypedDict) is forbidden in python/pgdorm/",
            )
        )
    elif isinstance(node, ast.Assign):
        _check_typed_dict_assign(node, rel, out)


def check_no_internal_typed_dict(tree: ast.Module, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("python/pgdorm/"):
        return
    for node in tree.body:
        _check_typed_dict_stmt(node, rel, out)


_FORBIDDEN_JSON_COL_NAMES: frozenset[str] = frozenset(
    {"Json", "Jsonb", "JsonPath", "dict", "frozendict"}
)


def _is_col_annotation(ann: ast.expr) -> ast.expr | None:
    if not isinstance(ann, ast.Subscript):
        return None
    val = ann.value
    is_col = (isinstance(val, ast.Name) and val.id == "Col") or (
        isinstance(val, ast.Attribute) and val.attr == "Col"
    )
    return ann.slice if is_col else None


def _contains_forbidden_json_type(expr: ast.expr) -> str | None:
    for node in ast.walk(expr):
        if isinstance(node, ast.Name) and node.id in _FORBIDDEN_JSON_COL_NAMES:
            return node.id
        if isinstance(node, ast.Attribute) and node.attr in _FORBIDDEN_JSON_COL_NAMES:
            return node.attr
    return None


def check_no_json_table_columns(tree: ast.Module, rel: str, out: list[LintIssue]) -> None:
    if not (rel.startswith(("python/pgdorm/", "examples/schema/"))):
        return
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.AnnAssign)
            and (inner := _is_col_annotation(node.annotation))
            and (bad := _contains_forbidden_json_type(inner)) is not None
        ):
            out.append(
                LintIssue(
                    rule="no-json-table-columns",
                    path=rel,
                    line=node.lineno,
                    message=f"JSON/JSONB table column type {bad!r} is forbidden",
                )
            )


def _is_bare_value_error_raise(node: ast.Raise) -> bool:
    exc = node.exc
    if isinstance(exc, ast.Name) and exc.id == "ValueError":
        return True
    return (
        isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name) and exc.func.id == "ValueError"
    )


def check_no_compile_value_error(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    if not (rel.startswith("python/pgdorm/query/_compile") and rel.endswith(".py")):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and _is_bare_value_error_raise(node):
            out.append(
                LintIssue(
                    rule="no-compile-value-error",
                    path=rel,
                    line=node.lineno,
                    message=(
                        "raise QueryBuildError instead of bare ValueError in query/_compile*.py"
                    ),
                )
            )


def _is_narrowing_predicate(expr: ast.expr) -> bool:
    if isinstance(expr, ast.BoolOp):
        return all(_is_narrowing_predicate(v) for v in expr.values)
    if isinstance(expr, ast.Compare):
        return (
            len(expr.ops) == 1
            and isinstance(expr.ops[0], (ast.Is, ast.IsNot))
            and len(expr.comparators) == 1
            and isinstance(expr.comparators[0], ast.Constant)
            and expr.comparators[0].value is None
        )
    if isinstance(expr, ast.Call):
        return (
            isinstance(expr.func, ast.Name)
            and expr.func.id in {"isinstance", "issubclass"}
            and len(expr.args) == 2
            and not expr.keywords
        )
    return False


def check_non_narrowing_assert(node: ast.Assert, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("python/pgdorm/"):
        return
    if not _is_narrowing_predicate(node.test):
        out.append(
            LintIssue(
                rule="non-narrowing-assert",
                path=rel,
                line=node.lineno,
                message=(
                    "non-narrowing `assert` in python/pgdorm/ is stripped under `python -O`; "
                    "only `is None`/`is not None`, `isinstance(...)`, `issubclass(...)` "
                    "narrowing asserts are allowed (use an explicit `if ...: raise ...`)"
                ),
            )
        )
