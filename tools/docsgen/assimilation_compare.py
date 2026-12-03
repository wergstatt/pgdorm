"""Table-aligned side-by-side Before ↔ After schema comparison renderer."""

import ast
import re
from dataclasses import dataclass
from html import escape
from pathlib import Path

from docsgen.paths import REPO_ROOT

_CAMEL_1_RE = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_2_RE = re.compile(r"([a-z0-9])([A-Z])")
_CREATE_TABLE_RE = re.compile(
    r"^\s*CREATE\s+(?:UNLOGGED\s+|TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r'(?:(?:"?[\w]+"?)\.)?"?([\w]+)"?',
    re.IGNORECASE,
)
_CREATE_INDEX_RE = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    r'[^\n]*?\bON\s+(?:ONLY\s+)?(?:(?:"?[\w]+"?)\.)?"?([\w]+)"?',
    re.IGNORECASE,
)
_ALTER_TABLE_RE = re.compile(
    r'^\s*ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?:(?:"?[\w]+"?)\.)?"?([\w]+)"?',
    re.IGNORECASE,
)
_CREATE_TYPE_RE = re.compile(
    r'^\s*CREATE\s+TYPE\s+(?:(?:"?[\w]+"?)\.)?"?([\w]+)"?',
    re.IGNORECASE,
)
_UNMANAGED_STMT_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?"
    r"(?:MATERIALIZED\s+VIEW|VIEW|FUNCTION|PROCEDURE|TRIGGER)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _TableMapInfo:
    old_table: str
    target: str
    columns: tuple[tuple[str, str], ...]
    as_type_table: bool
    pk_strategy: str
    migrate_serial_to_identity: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParsedScaffold:
    imports_src: str
    table_classes: tuple[tuple[str, str, str], ...]  # (table_name, class_name, code)
    mappings_by_target: dict[str, _TableMapInfo]
    ignore_tables: frozenset[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParsedPySource:
    imports_src: str
    tables: dict[str, str]


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParsedSqlSchema:
    tables: dict[str, str]
    unmanaged: str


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


def _parse_adoption_map(call: ast.Call) -> tuple[dict[str, _TableMapInfo], frozenset[str]]:
    by_target: dict[str, _TableMapInfo] = {}
    ignored: set[str] = set()
    for kw in call.keywords:
        if kw.arg == "tables" and isinstance(kw.value, ast.Dict):
            for k_node, v_node in zip(kw.value.keys, kw.value.values, strict=True):
                if k_node is None or not isinstance(v_node, ast.Call):
                    continue
                old_tbl = _const_str(k_node)
                if old_tbl is None:
                    continue
                target = old_tbl
                cols: list[tuple[str, str]] = []
                as_tt = False
                pk_strat = "keep"
                mig_ser = False
                for mkw in v_node.keywords:
                    if mkw.arg == "target" and (s := _const_str(mkw.value)) is not None:
                        target = s
                    elif mkw.arg == "columns" and isinstance(mkw.value, ast.Dict):
                        for ck, cv in zip(mkw.value.keys, mkw.value.values, strict=True):
                            if ck is not None:
                                cks = _const_str(ck)
                                cvs = _const_str(cv)
                                if cks is not None and cvs is not None:
                                    cols.append((cks, cvs))
                    elif mkw.arg == "as_type_table":
                        as_tt = _const_bool(mkw.value)
                    elif mkw.arg == "pk_strategy" and (s := _const_str(mkw.value)) is not None:
                        pk_strat = s
                    elif mkw.arg == "migrate_serial_to_identity":
                        mig_ser = _const_bool(mkw.value)
                by_target[target] = _TableMapInfo(
                    old_table=old_tbl,
                    target=target,
                    columns=tuple(cols),
                    as_type_table=as_tt,
                    pk_strategy=pk_strat,
                    migrate_serial_to_identity=mig_ser,
                )
        elif kw.arg == "ignore_tables" and isinstance(kw.value, ast.Call) and kw.value.args:
            arg = kw.value.args[0]
            if isinstance(arg, (ast.Set, ast.Tuple, ast.List)):
                for elt in arg.elts:
                    if (s := _const_str(elt)) is not None:
                        ignored.add(s)
    return by_target, frozenset(ignored)


def _parse_scaffold(text: str) -> _ParsedScaffold:
    lines = text.splitlines()
    tree = ast.parse(text)
    import_blocks: list[str] = []
    enums: dict[str, str] = {}
    table_classes: list[tuple[str, str, str]] = []
    mappings_by_target: dict[str, _TableMapInfo] = {}
    ignore_tables: frozenset[str] = frozenset()

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            import_blocks.append(_node_src(lines, node))
        elif isinstance(node, ast.ClassDef):
            src = _node_src(lines, node)
            base_names = {
                b.attr if isinstance(b, ast.Attribute) else b.id
                for b in node.bases
                if isinstance(b, (ast.Attribute, ast.Name))
            }
            if base_names & {"IntEnum", "Enum", "StrEnum"}:
                enums[node.name] = src
            elif base_names & {"Table", "TypeTable"}:
                enum_prefix = ""
                for kw in node.keywords:
                    if kw.arg == "enum" and isinstance(kw.value, ast.Name):
                        enum_src = enums.get(kw.value.id)
                        if enum_src:
                            enum_prefix = f"{enum_src}\n\n\n"
                table_classes.append((_camel_to_snake(node.name), node.name, f"{enum_prefix}{src}"))
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if (
                    isinstance(tgt, ast.Name)
                    and tgt.id == "ADOPTION_MAP"
                    and isinstance(node.value, ast.Call)
                ):
                    mappings_by_target, ignore_tables = _parse_adoption_map(node.value)

    return _ParsedScaffold(
        imports_src="\n".join(import_blocks),
        table_classes=tuple(table_classes),
        mappings_by_target=mappings_by_target,
        ignore_tables=ignore_tables,
    )


def _class_tablename(node: ast.ClassDef) -> str | None:
    for kw in node.keywords:
        if kw.arg == "tablename" and (s := _const_str(kw.value)) is not None:
            return s
    app_label: str | None = None
    for stmt in node.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "__tablename__":
                    return _const_str(stmt.value)
        elif isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
            for mstmt in stmt.body:
                if isinstance(mstmt, ast.Assign):
                    for mtgt in mstmt.targets:
                        if not isinstance(mtgt, ast.Name):
                            continue
                        if mtgt.id in {"table", "table_name"}:
                            if (s := _const_str(mstmt.value)) is not None:
                                return s
                        elif mtgt.id == "app_label":
                            app_label = _const_str(mstmt.value)
    if app_label is not None:
        return f"{app_label}_{node.name.lower()}"
    return None


def _parse_py_source(text: str) -> _ParsedPySource:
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
            fn = node.value.func
            fn_name = (
                fn.attr
                if isinstance(fn, ast.Attribute)
                else (fn.id if isinstance(fn, ast.Name) else "")
            )
            if (
                fn_name == "Table"
                and node.value.args
                and (tbl := _const_str(node.value.args[0])) is not None
            ):
                tables[tbl] = _node_src(lines, node)
            else:
                setup_blocks.append("\n" + _node_src(lines, node))

    return _ParsedPySource(
        imports_src="\n".join(setup_blocks).strip(),
        tables=tables,
    )


def _split_sql_statements(sql: str) -> list[str]:
    """Split top-level PostgreSQL DDL statements respecting single quotes, comments, and `$$`."""
    stmts: list[str] = []
    buf: list[str] = []
    i, n = 0, len(sql)
    in_single = False
    in_line_comment = False
    dollar_tag: str | None = None

    while i < n:
        ch = sql[i]
        if in_line_comment:
            buf.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if dollar_tag is not None:
            if sql.startswith(dollar_tag, i):
                buf.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
            else:
                buf.append(ch)
                i += 1
            continue
        if in_single:
            buf.append(ch)
            if ch == "'" and i + 1 < n and sql[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            in_line_comment = True
            buf.append("--")
            i += 2
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == "$":
            m = re.match(r"\$[A-Za-z_0-9]*\$", sql[i:])
            if m:
                dollar_tag = m.group(0)
                buf.append(dollar_tag)
                i += len(dollar_tag)
                continue
        if ch == ";":
            buf.append(ch)
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _parse_sql_schema(sql: str) -> _ParsedSqlSchema:
    table_stmts: dict[str, list[str]] = {}
    type_stmts: dict[str, str] = {}
    unmanaged: list[str] = []

    for stmt in _split_sql_statements(sql):
        if (
            (m := _CREATE_TABLE_RE.match(stmt))
            or (m := _CREATE_INDEX_RE.match(stmt))
            or (m := _ALTER_TABLE_RE.match(stmt))
        ):
            table_stmts.setdefault(m.group(1), []).append(stmt)
        elif m := _CREATE_TYPE_RE.match(stmt):
            type_stmts[m.group(1)] = stmt
        elif _UNMANAGED_STMT_RE.match(stmt):
            unmanaged.append(stmt)

    # Attach CREATE TYPE ... AS ENUM above the first table that references it.
    for tname, tstmt in type_stmts.items():
        pat = re.compile(rf"\b{re.escape(tname)}\b")
        attached = False
        for tbl, parts in table_stmts.items():
            if any(pat.search(p) for p in parts):
                table_stmts[tbl].insert(0, tstmt)
                attached = True
                break
        if not attached:
            unmanaged.insert(0, tstmt)

    return _ParsedSqlSchema(
        tables={k: "\n\n".join(v) for k, v in table_stmts.items()},
        unmanaged="\n\n".join(unmanaged),
    )


def _fence(lang: str, body: str, title: str = "") -> str:
    info = f' title="{title}"' if title else ""
    return f"```{lang}{info}\n{body.rstrip()}\n```"


def _tab_block(label: str, body: str) -> str:
    return "\n".join(
        (
            f'<details class="contender" data-label="{label}" markdown="1">',
            f"<summary>{label}</summary>",
            "",
            body,
            "",
            "</details>",
        )
    )


def _pills_html(pills: list[tuple[str, str]]) -> str:
    return "".join(
        f'<span class="dorm-pill dorm-pill--{tone}">{escape(txt)}</span>' for txt, tone in pills
    )


def _table_pills(info: _TableMapInfo | None, *, implicit_sql: bool) -> list[tuple[str, str]]:
    if info is None:
        return []
    pills: list[tuple[str, str]] = []
    if info.as_type_table:
        pills.append(("TypeTable + IntEnum", "ok"))
    if info.old_table.endswith("_type") and not info.as_type_table:
        pills.append(("_type clash resolved", "warn"))
    if info.pk_strategy == "add_surrogate":
        pills.append((f"+ {info.target}_id IDENTITY", "primary"))
    if info.migrate_serial_to_identity:
        pills.append(("SERIAL → IDENTITY", "ok"))
    for old_col, new_col in info.columns[:2]:
        pills.append((f"{old_col} → {new_col}", "primary"))
    if len(info.columns) > 2:
        pills.append((f"+{len(info.columns) - 2} col renames", "primary"))
    if implicit_sql:
        pills.append(("Implicit M2M DDL", "warn"))
    return pills


def _compare_row(
    *,
    bar_title_html: str,
    pills: list[tuple[str, str]],
    before_label: str,
    before_body_md: str,
    after_label: str,
    after_body_md: str,
) -> list[str]:
    pills_span = f'<div class="dorm-compare__pills">{_pills_html(pills)}</div>' if pills else ""
    before_lbl = escape(before_label)
    after_lbl = escape(after_label)
    return [
        '<div class="dorm-compare__row" markdown="1">',
        f'<div class="dorm-compare__bar">'
        f'<span class="dorm-compare__title">{bar_title_html}</span>{pills_span}</div>',
        '<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">',
        f'<div class="dorm-compare__pane-label" aria-hidden="true">Before · {before_lbl}</div>',
        "",
        before_body_md,
        "",
        "</div>",
        '<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">',
        f'<div class="dorm-compare__pane-label" aria-hidden="true">After · {after_lbl}</div>',
        "",
        after_body_md,
        "",
        "</div>",
        "</div>",
        "",
    ]


def render_compare(cdir: Path, before_label: str) -> str:
    """Render an aligned table-by-table Before ↔ After schema comparison + complete file tabs."""
    captured = cdir / "__captured__"
    scaf_path = captured / "scaffold.py.txt"
    schema_sql_path = cdir / "schema.sql"
    src_py_path = cdir / "source.py.txt"
    seed_sql_path = cdir / "seed.sql"

    scaf_text = scaf_path.read_text(encoding="utf-8")
    sql_text = schema_sql_path.read_text(encoding="utf-8")
    scaffold = _parse_scaffold(scaf_text)
    sql_schema = _parse_sql_schema(sql_text)
    py_source = (
        _parse_py_source(src_py_path.read_text(encoding="utf-8")) if src_py_path.is_file() else None
    )

    after_label = "pgdorm (scaffolded)"
    b_head = escape(before_label)
    a_head = escape(after_label)
    lines: list[str] = [
        '<div class="dorm-compare" markdown="1">',
        '<div class="dorm-compare__head" aria-hidden="true">',
        f'<div class="dorm-compare__col-head dorm-compare__col-head--before">'
        f"Before · {b_head}</div>",
        f'<div class="dorm-compare__col-head dorm-compare__col-head--after">After · {a_head}</div>',
        "</div>",
        "",
    ]

    # Optional Row 0: Python imports & Base setup when comparing ORM -> pgdorm.
    if py_source is not None and py_source.imports_src:
        lines.extend(
            _compare_row(
                bar_title_html="Imports &amp; base setup",
                pills=[],
                before_label=before_label,
                before_body_md=_fence("python", py_source.imports_src),
                after_label=after_label,
                after_body_md=_fence("python", scaffold.imports_src),
            )
        )

    # Synchronized table-by-table rows in scaffolded dependency order.
    for new_table, _cls_name, after_src in scaffold.table_classes:
        info = scaffold.mappings_by_target.get(new_table)
        old_table = info.old_table if info is not None else new_table

        implicit_sql = False
        if py_source is not None and old_table in py_source.tables:
            before_md = _fence("python", py_source.tables[old_table])
        elif old_table in sql_schema.tables:
            implicit_sql = py_source is not None
            before_md = _fence("sql", sql_schema.tables[old_table])
        else:
            esc_old = escape(old_table)
            before_md = f'<div class="dorm-compare__note"><p>Table <code>{esc_old}</code></p></div>'

        if old_table != new_table:
            title_html = f"<code>{escape(old_table)}</code> → <code>{escape(new_table)}</code>"
        else:
            title_html = f"<code>{escape(new_table)}</code>"

        lines.extend(
            _compare_row(
                bar_title_html=title_html,
                pills=_table_pills(info, implicit_sql=implicit_sql),
                before_label=before_label,
                before_body_md=before_md,
                after_label=after_label,
                after_body_md=_fence("python", after_src),
            )
        )

    # Optional row for ignored framework tables (alembic_version, django_migrations, ...).
    ignored_in_sql = [t for t in sorted(scaffold.ignore_tables) if t in sql_schema.tables]
    if ignored_in_sql:
        ignored_ddl = "\n\n".join(sql_schema.tables[t] for t in ignored_in_sql)
        ignored_code = ", ".join(f"<code>{escape(t)}</code>" for t in ignored_in_sql)
        lines.extend(
            _compare_row(
                bar_title_html="Ignored framework tables",
                pills=[("--ignore-table", "ok"), ("Preserved untouched", "ok")],
                before_label="PostgreSQL DDL",
                before_body_md=_fence("sql", ignored_ddl),
                after_label=after_label,
                after_body_md=(
                    '<div class="dorm-compare__note">'
                    "<p><strong>Left completely untouched</strong> via "
                    f"<code>ignore_tables</code> ({ignored_code}). "
                    "Never audited, renamed, or dropped by <code>pgdorm.migrate</code> — "
                    "even when a legacy table name ends in <code>_type</code>.</p>"
                    "</div>"
                ),
            )
        )

    # Optional row for unmanaged PostgreSQL objects (views, matviews, functions, triggers).
    if sql_schema.unmanaged:
        lines.extend(
            _compare_row(
                bar_title_html="Unmanaged PostgreSQL objects",
                pills=[("Preserved outside pgdorm", "warn")],
                before_label="PostgreSQL DDL",
                before_body_md=_fence("sql", sql_schema.unmanaged),
                after_label=after_label,
                after_body_md=(
                    '<div class="dorm-compare__note dorm-compare__note--warn">'
                    "<p><strong>Preserved untouched</strong> outside <code>_pgdorm</code>. "
                    "Live definitions are exported in <code>audit-schema --json</code>; "
                    "views referencing renamed tables are dropped and recreated atomically "
                    "inside Phase 3 via <code>execute_plan_tx()</code>.</p>"
                    "</div>"
                ),
            )
        )

    lines.append("</div>")
    lines.append("")

    # Complete copy-pasteable files underneath in tabs.
    tabs: list[str] = []
    rel_scaf = scaf_path.relative_to(REPO_ROOT).as_posix()
    tabs.append(
        _tab_block(
            "Complete app/models.py (with ADOPTION_MAP & APP)",
            _fence("python", scaf_text, title=f"Generated by pgdorm scaffold · {rel_scaf}"),
        )
    )
    if src_py_path.is_file():
        rel_py = src_py_path.relative_to(REPO_ROOT).as_posix()
        tabs.append(
            _tab_block(
                f"Complete Original Models ({before_label})",
                _fence("python", src_py_path.read_text(encoding="utf-8"), title=rel_py),
            )
        )
    rel_sql = schema_sql_path.relative_to(REPO_ROOT).as_posix()
    tabs.append(
        _tab_block(
            "PostgreSQL DDL (schema.sql)",
            _fence("sql", sql_text, title=rel_sql),
        )
    )
    if seed_sql_path.is_file():
        rel_seed = seed_sql_path.relative_to(REPO_ROOT).as_posix()
        tabs.append(
            _tab_block(
                "Live Seed Data (seed.sql)",
                _fence("sql", seed_sql_path.read_text(encoding="utf-8"), title=rel_seed),
            )
        )

    lines.append("\n\n".join(tabs))
    return "\n".join(lines)
