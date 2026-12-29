"""AST dataclass, typing-boundary, and domain-invariant lint rules."""

import ast
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_TYPING_BOUNDARY_RE = re.compile(r"#\s*typing-boundary:\s*\S+")
_GETATTR_BOUNDARY_RE = re.compile(r"#\s*getattr-boundary:\s*\S+")
_COVERAGE_PRAGMA_INLINE_RE = re.compile(r"#\s*pragma:\s*no\s+cover\b.*#\s*\S+")
_COVERAGE_BOUNDARY_RE = re.compile(r"#\s*coverage-boundary:\s*\S+")
_ALLOWED_PRIVATE_GETATTR_ATTRS: frozenset[str] = frozenset({"_fields", "_pgdorm_test_failed"})
_ALLOWED_TYPED_DICTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("python/pgdorm/runtime/_primitives/_trace.py", "RawPlanNodeDict"),
    }
)
_ALLOWED_TYPED_DICT_FILES: frozenset[str] = frozenset({rel for rel, _ in _ALLOWED_TYPED_DICTS})
_FORBIDDEN_JSON_COL_NAMES: frozenset[str] = frozenset(
    {"Json", "Jsonb", "JsonPath", "dict", "frozendict"}
)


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
    ty_ignore_count: int = 0
    coverage_pragma_count: int = 0
    public_object_count: int = 0
    ast_object_param_count: int = 0
    getattr_call_count: int = 0

    def errors_for(self, *rules: str) -> list[str]:
        wanted = frozenset(rules)
        return [i.format() for i in self.issues if i.rule in wanted]


@dataclass(frozen=True, kw_only=True, slots=True)
class LintLimits:
    typing_casts: int = 15
    ty_ignores: int = 350
    coverage_pragmas: int | None = None
    typing_public_objects: int = 600
    typing_ast_objects: int | None = None
    getattr_calls: int | None = None


def load_lint_limits(root: Path = REPO_ROOT) -> LintLimits:
    budget_path = root / "tools" / "archmap" / "budget.toml"
    if not budget_path.is_file():
        return LintLimits()
    data = tomllib.loads(budget_path.read_text(encoding="utf-8"))
    lim = data.get("limits", {})
    raw_cov_pragmas = lim.get("coverage_pragmas")
    raw_ast_objects = lim.get("typing_ast_objects")
    raw_getattrs = lim.get("getattr_calls")
    return LintLimits(
        typing_casts=int(lim.get("typing_casts", 15)),
        ty_ignores=int(lim.get("ty_ignores", 350)),
        coverage_pragmas=int(raw_cov_pragmas) if raw_cov_pragmas is not None else None,
        typing_public_objects=int(lim.get("typing_public_objects", 600)),
        typing_ast_objects=int(raw_ast_objects) if raw_ast_objects is not None else None,
        getattr_calls=int(raw_getattrs) if raw_getattrs is not None else None,
    )


def _has_line_comment(lines: Sequence[str], lineno: int, pattern: re.Pattern[str]) -> bool:
    if not (1 <= lineno <= len(lines)):
        return False
    window = [lines[lineno - 1]]
    prev = lineno - 2
    while prev >= 0 and not lines[prev].strip():
        prev -= 1
    if prev >= 0:
        window.append(lines[prev])
    return any(pattern.search(line) for line in window)


def has_typing_boundary_comment(lines: Sequence[str], lineno: int) -> bool:
    return _has_line_comment(lines, lineno, _TYPING_BOUNDARY_RE)


def has_getattr_boundary_comment(lines: Sequence[str], lineno: int) -> bool:
    return _has_line_comment(lines, lineno, _GETATTR_BOUNDARY_RE)


def has_coverage_reason(lines: Sequence[str], lineno: int, tok_text: str) -> bool:
    if _COVERAGE_PRAGMA_INLINE_RE.search(tok_text):
        return True
    prev = lineno - 2
    while prev >= 0 and not lines[prev].strip():
        prev -= 1
    return prev >= 0 and bool(_COVERAGE_BOUNDARY_RE.search(lines[prev]))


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


def is_getattr_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
    )


def _getattr_literal_attr(node: ast.Call) -> str | None:
    if (
        len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    ):
        return node.args[1].value
    return None


def _contains_literal_getattr(expr: ast.expr) -> bool:
    for sub in ast.walk(expr):
        if is_getattr_call(sub):
            assert isinstance(sub, ast.Call)
            if _getattr_literal_attr(sub) is not None:
                return True
    return False


def _check_getattr_call(node: ast.Call, lines: list[str], rel: str, out: list[LintIssue]) -> None:
    attr = _getattr_literal_attr(node)
    if attr is None or has_getattr_boundary_comment(lines, node.lineno):
        return
    if attr.startswith("__pg_"):
        out.append(
            LintIssue(
                rule="getattr-pg-dunder",
                path=rel,
                line=node.lineno,
                message=(
                    f"probing {attr!r} via getattr is forbidden; "
                    "use `TableInfo.of()` / `TableInfo.try_of()` / `cls.__pg_meta__`"
                ),
            )
        )
        return
    is_dunder = attr.startswith("__") and attr.endswith("__")
    if attr.startswith("_") and not is_dunder and attr not in _ALLOWED_PRIVATE_GETATTR_ATTRS:
        out.append(
            LintIssue(
                rule="getattr-private-attr",
                path=rel,
                line=node.lineno,
                message=(
                    f"probing private attribute {attr!r} via getattr is forbidden; "
                    "expose a typed attribute or `Protocol`"
                ),
            )
        )


def check_getattr_hygiene(tree: ast.AST, lines: list[str], rel: str, out: list[LintIssue]) -> int:
    """Enforce typed dataclass/TableInfo access over `getattr` in `python/pgdorm/`."""
    if not rel.startswith("python/pgdorm/"):
        return 0
    total = 0
    for node in ast.walk(tree):
        if is_getattr_call(node):
            assert isinstance(node, ast.Call)
            total += 1
            _check_getattr_call(node, lines, rel, out)
        elif (
            isinstance(node, ast.BoolOp)
            and isinstance(node.op, ast.Or)
            and sum(1 for v in node.values if _contains_literal_getattr(v)) >= 2
            and not has_getattr_boundary_comment(lines, node.lineno)
        ):
            out.append(
                LintIssue(
                    rule="getattr-or-chain",
                    path=rel,
                    line=node.lineno,
                    message=(
                        "multi-`getattr` `or`-chain is forbidden; "
                        "unify parallel specs into a typed dataclass or `Protocol`"
                    ),
                )
            )
    return total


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
