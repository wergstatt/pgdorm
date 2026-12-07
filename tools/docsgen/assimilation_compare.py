"""Table-aligned side-by-side Before ↔ After schema comparison renderer."""

from html import escape
from pathlib import Path

from docsgen.assimilation_parse import (
    ParsedPySource,
    ParsedSqlSchema,
    TableMapInfo,
    parse_py_source,
    parse_scaffold,
    parse_sql_schema,
)
from docsgen.paths import REPO_ROOT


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


def _table_pills(info: TableMapInfo | None, *, implicit_sql: bool) -> list[tuple[str, str]]:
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


def _render_table_row(
    new_table: str,
    after_src: str,
    info: TableMapInfo | None,
    py_source: ParsedPySource | None,
    sql_schema: ParsedSqlSchema,
    before_label: str,
    after_label: str,
) -> list[str]:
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

    title_html = (
        f"<code>{escape(old_table)}</code> → <code>{escape(new_table)}</code>"
        if old_table != new_table
        else f"<code>{escape(new_table)}</code>"
    )
    return _compare_row(
        bar_title_html=title_html,
        pills=_table_pills(info, implicit_sql=implicit_sql),
        before_label=before_label,
        before_body_md=before_md,
        after_label=after_label,
        after_body_md=_fence("python", after_src),
    )


def _render_ignored_row(
    ignored_in_sql: list[str], sql_schema: ParsedSqlSchema, after_label: str
) -> list[str]:
    ignored_ddl = "\n\n".join(sql_schema.tables[t] for t in ignored_in_sql)
    ignored_code = ", ".join(f"<code>{escape(t)}</code>" for t in ignored_in_sql)
    return _compare_row(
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


def _render_unmanaged_row(unmanaged_sql: str, after_label: str) -> list[str]:
    return _compare_row(
        bar_title_html="Unmanaged PostgreSQL objects",
        pills=[("Preserved outside pgdorm", "warn")],
        before_label="PostgreSQL DDL",
        before_body_md=_fence("sql", unmanaged_sql),
        after_label=after_label,
        after_body_md=(
            '<div class="dorm-compare__note dorm-compare__note--warn">'
            "<p><strong>Preserved untouched</strong> outside <code>_pgdorm</code>. "
            "Live definitions are exported in <code>pgdorm adopt audit --json</code>; "
            "views referencing renamed tables are dropped and recreated atomically "
            "inside Phase 3 via <code>execute_plan_tx()</code>.</p>"
            "</div>"
        ),
    )


def _render_file_tabs(
    scaf_path: Path,
    scaf_text: str,
    src_py_path: Path,
    schema_sql_path: Path,
    sql_text: str,
    seed_sql_path: Path,
    before_label: str,
) -> str:
    scaf_rel = scaf_path.relative_to(REPO_ROOT).as_posix()
    tabs: list[str] = [
        _tab_block(
            "Complete app/models.py (with ADOPTION_MAP & APP)",
            _fence("python", scaf_text, title=f"Generated by pgdorm adopt scaffold · {scaf_rel}"),
        )
    ]
    if src_py_path.is_file():
        tabs.append(
            _tab_block(
                f"Complete Original Models ({before_label})",
                _fence(
                    "python",
                    src_py_path.read_text(encoding="utf-8"),
                    title=src_py_path.relative_to(REPO_ROOT).as_posix(),
                ),
            )
        )
    tabs.append(
        _tab_block(
            "PostgreSQL DDL (schema.sql)",
            _fence("sql", sql_text, title=schema_sql_path.relative_to(REPO_ROOT).as_posix()),
        )
    )
    if seed_sql_path.is_file():
        tabs.append(
            _tab_block(
                "Live Seed Data (seed.sql)",
                _fence(
                    "sql",
                    seed_sql_path.read_text(encoding="utf-8"),
                    title=seed_sql_path.relative_to(REPO_ROOT).as_posix(),
                ),
            )
        )
    return "\n\n".join(tabs)


def render_compare(cdir: Path, before_label: str) -> str:
    """Render an aligned table-by-table Before ↔ After schema comparison + complete file tabs."""
    scaf_path = cdir / "__captured__" / "scaffold.py.txt"
    schema_sql_path = cdir / "schema.sql"
    src_py_path = cdir / "source.py.txt"
    seed_sql_path = cdir / "seed.sql"

    scaf_text = scaf_path.read_text(encoding="utf-8")
    sql_text = schema_sql_path.read_text(encoding="utf-8")
    scaffold = parse_scaffold(scaf_text)
    sql_schema = parse_sql_schema(sql_text)
    py_source = (
        parse_py_source(src_py_path.read_text(encoding="utf-8")) if src_py_path.is_file() else None
    )

    after_label = "pgdorm (scaffolded)"
    lines: list[str] = [
        '<div class="dorm-compare" markdown="1">',
        '<div class="dorm-compare__head" aria-hidden="true">',
        f'<div class="dorm-compare__col-head dorm-compare__col-head--before">'
        f"Before · {escape(before_label)}</div>",
        f'<div class="dorm-compare__col-head dorm-compare__col-head--after">'
        f"After · {escape(after_label)}</div>",
        "</div>",
        "",
    ]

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

    for new_table, _cls_name, after_src in scaffold.table_classes:
        lines.extend(
            _render_table_row(
                new_table,
                after_src,
                scaffold.mappings_by_target.get(new_table),
                py_source,
                sql_schema,
                before_label,
                after_label,
            )
        )

    if ignored := [t for t in sorted(scaffold.ignore_tables) if t in sql_schema.tables]:
        lines.extend(_render_ignored_row(ignored, sql_schema, after_label))
    if sql_schema.unmanaged:
        lines.extend(_render_unmanaged_row(sql_schema.unmanaged, after_label))

    lines.extend(["</div>", ""])
    lines.append(
        _render_file_tabs(
            scaf_path,
            scaf_text,
            src_py_path,
            schema_sql_path,
            sql_text,
            seed_sql_path,
            before_label,
        )
    )
    return "\n".join(lines)
