"""Python AST parsers for assimilation schema comparisons."""

import ast
import re
from dataclasses import dataclass

from docsgen.assimilation_sql import ParsedSqlSchema, parse_sql_schema

__all__ = (
    "ParsedPySource",
    "ParsedScaffold",
    "ParsedSqlSchema",
    "TableMapInfo",
    "parse_py_source",
    "parse_scaffold",
    "parse_sql_schema",
)

_CAMEL_1_RE = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_2_RE = re.compile(r"([a-z0-9])([A-Z])")


@dataclass(frozen=True, kw_only=True, slots=True)
class TableMapInfo:
    old_table: str
    target: str
    columns: tuple[tuple[str, str], ...]
    as_type_table: bool
    pk_strategy: str
    migrate_serial_to_identity: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedScaffold:
    imports_src: str
    table_classes: tuple[tuple[str, str, str], ...]  # (table_name, class_name, code)
    mappings_by_target: dict[str, TableMapInfo]
    ignore_tables: frozenset[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedPySource:
    imports_src: str
    tables: dict[str, str]


def _camel_to_snake(name: str) -> str:
    s1 = _CAMEL_1_RE.sub(r"\1_\2", name)
    return _CAMEL_2_RE.sub(r"\1_\2", s1).lower()


def _node_src(lines: list[str], node: ast.stmt) -> str:
    start = node.lineno
    if (
        isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.decorator_list
    ):
        start = min(start, *(d.lineno for d in node.decorator_list))
    assert node.end_lineno is not None
    return "\n".join(lines[start - 1 : node.end_lineno])


def _const_str(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return node.attr.lower() if isinstance(node, ast.Attribute) else None


def _const_bool(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and bool(node.value)


def _parse_columns_dict(node: ast.Dict) -> tuple[tuple[str, str], ...]:
    cols: list[tuple[str, str]] = []
    for ck, cv in zip(node.keys, node.values, strict=True):
        if ck is None:
            continue
        cks, cvs = _const_str(ck), _const_str(cv)
        if cks is not None and cvs is not None:
            cols.append((cks, cvs))
    return tuple(cols)


def _parse_table_mapping(old_tbl: str, call: ast.Call) -> TableMapInfo:
    target = old_tbl
    cols: tuple[tuple[str, str], ...] = ()
    as_tt = False
    pk_strat = "keep"
    mig_ser = False
    for mkw in call.keywords:
        if mkw.arg == "target" and (s := _const_str(mkw.value)) is not None:
            target = s
        elif mkw.arg == "columns" and isinstance(mkw.value, ast.Dict):
            cols = _parse_columns_dict(mkw.value)
        elif mkw.arg == "as_type_table":
            as_tt = _const_bool(mkw.value)
        elif mkw.arg == "pk_strategy" and (s := _const_str(mkw.value)) is not None:
            pk_strat = s
        elif mkw.arg == "migrate_serial_to_identity":
            mig_ser = _const_bool(mkw.value)
    return TableMapInfo(
        old_table=old_tbl,
        target=target,
        columns=cols,
        as_type_table=as_tt,
        pk_strategy=pk_strat,
        migrate_serial_to_identity=mig_ser,
    )


def _parse_tables_dict(node: ast.Dict) -> dict[str, TableMapInfo]:
    by_target: dict[str, TableMapInfo] = {}
    for k_node, v_node in zip(node.keys, node.values, strict=True):
        if k_node is None or not isinstance(v_node, ast.Call):
            continue
        old_tbl = _const_str(k_node)
        if old_tbl is not None:
            info = _parse_table_mapping(old_tbl, v_node)
            by_target[info.target] = info
    return by_target


def _parse_ignore_tables(node: ast.expr) -> frozenset[str]:
    if not isinstance(node, ast.Call) or not node.args:
        return frozenset()
    arg = node.args[0]
    if not isinstance(arg, (ast.Set, ast.Tuple, ast.List)):
        return frozenset()
    return frozenset(s for elt in arg.elts if (s := _const_str(elt)) is not None)


def _parse_adoption_map(call: ast.Call) -> tuple[dict[str, TableMapInfo], frozenset[str]]:
    by_target: dict[str, TableMapInfo] = {}
    ignored: frozenset[str] = frozenset()
    for kw in call.keywords:
        if kw.arg == "tables" and isinstance(kw.value, ast.Dict):
            by_target = _parse_tables_dict(kw.value)
        elif kw.arg == "ignore_tables":
            ignored = _parse_ignore_tables(kw.value)
    return by_target, ignored


def _enum_prefix(node: ast.ClassDef, enums: dict[str, str]) -> str:
    for kw in node.keywords:
        if (
            kw.arg == "enum"
            and isinstance(kw.value, ast.Name)
            and (enum_src := enums.get(kw.value.id))
        ):
            return f"{enum_src}\n\n\n"
    return ""


def _class_base_names(node: ast.ClassDef) -> set[str]:
    return {
        b.attr if isinstance(b, ast.Attribute) else b.id
        for b in node.bases
        if isinstance(b, (ast.Attribute, ast.Name))
    }


def _adoption_map_call(node: ast.Assign) -> ast.Call | None:
    if not isinstance(node.value, ast.Call):
        return None
    for tgt in node.targets:
        if isinstance(tgt, ast.Name) and tgt.id == "ADOPTION_MAP":
            return node.value
    return None


def parse_scaffold(text: str) -> ParsedScaffold:
    lines = text.splitlines()
    tree = ast.parse(text)
    import_blocks: list[str] = []
    enums: dict[str, str] = {}
    table_classes: list[tuple[str, str, str]] = []
    mappings_by_target: dict[str, TableMapInfo] = {}
    ignore_tables: frozenset[str] = frozenset()

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            import_blocks.append(_node_src(lines, node))
        elif isinstance(node, ast.ClassDef):
            src = _node_src(lines, node)
            bases = _class_base_names(node)
            if bases & {"IntEnum", "Enum", "StrEnum"}:
                enums[node.name] = src
            elif bases & {"Table", "TypeTable"}:
                prefix = _enum_prefix(node, enums)
                table_classes.append((_camel_to_snake(node.name), node.name, f"{prefix}{src}"))
        elif isinstance(node, ast.Assign) and (call := _adoption_map_call(node)) is not None:
            mappings_by_target, ignore_tables = _parse_adoption_map(call)

    return ParsedScaffold(
        imports_src="\n".join(import_blocks),
        table_classes=tuple(table_classes),
        mappings_by_target=mappings_by_target,
        ignore_tables=ignore_tables,
    )


def _meta_tablename(meta_cls: ast.ClassDef) -> tuple[str | None, str | None]:
    app_label: str | None = None
    for mstmt in meta_cls.body:
        if not isinstance(mstmt, ast.Assign):
            continue
        for mtgt in mstmt.targets:
            if not isinstance(mtgt, ast.Name):
                continue
            if mtgt.id in {"table", "table_name"} and (s := _const_str(mstmt.value)) is not None:
                return s, None
            if mtgt.id == "app_label":
                app_label = _const_str(mstmt.value)
    return None, app_label


def _assign_tablename(stmt: ast.Assign) -> str | None:
    for tgt in stmt.targets:
        if isinstance(tgt, ast.Name) and tgt.id == "__tablename__":
            return _const_str(stmt.value)
    return None


def _kw_tablename(node: ast.ClassDef) -> str | None:
    for kw in node.keywords:
        if kw.arg == "tablename" and (s := _const_str(kw.value)) is not None:
            return s
    return None


def _class_tablename(node: ast.ClassDef) -> str | None:
    if (kw_tbl := _kw_tablename(node)) is not None:
        return kw_tbl
    app_label: str | None = None
    for stmt in node.body:
        if isinstance(stmt, ast.Assign) and (tbl := _assign_tablename(stmt)) is not None:
            return tbl
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
            tbl, label = _meta_tablename(stmt)
            if tbl is not None:
                return tbl
            app_label = label or app_label
    return f"{app_label}_{node.name.lower()}" if app_label is not None else None


def _call_table_name(call: ast.Call) -> str | None:
    fn = call.func
    fn_name = (
        fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
    )
    if fn_name == "Table" and call.args:
        return _const_str(call.args[0])
    return None


def parse_py_source(text: str) -> ParsedPySource:
    lines = text.splitlines()
    tree = ast.parse(text)
    setup_blocks: list[str] = []
    tables: dict[str, str] = {}

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            setup_blocks.append(_node_src(lines, node))
        elif isinstance(node, ast.ClassDef):
            tbl = _class_tablename(node)
            if tbl is not None:
                tables[tbl] = _node_src(lines, node)
            else:
                setup_blocks.append("\n" + _node_src(lines, node))
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            tbl = _call_table_name(node.value)
            if tbl is not None:
                tables[tbl] = _node_src(lines, node)
            else:
                setup_blocks.append("\n" + _node_src(lines, node))

    return ParsedPySource(imports_src="\n".join(setup_blocks).strip(), tables=tables)
