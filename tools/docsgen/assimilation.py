"""Render live-verified Assimilation mosaic tiles and case walkthrough regions."""

import json
import re
from html import escape
from pathlib import Path
from typing import Any

from docsgen.assimilation_compare import render_compare
from docsgen.assimilation_tiles import (
    FRAMEWORK_TILES,
    PATTERN_TILES,
    AssimilationTile,
)
from docsgen.paths import DOCS_DIR, REPO_ROOT, rel_link

ONBOARDING_ROOT = REPO_ROOT / "tests" / "integration" / "migrations" / "onboarding"


_STEP_TX_RE = re.compile(r"^-- \[\d+\] ", re.MULTILINE)
_STEP_POST_RE = re.compile(r"^-- \[post-\d+\] ", re.MULTILINE)
_BACKTICK_RE = re.compile(r"`([^`]+)`")


def _case_dir(case_rel: str) -> Path:
    path = ONBOARDING_ROOT / case_rel
    if not path.is_dir():
        raise FileNotFoundError(f"Onboarding case directory not found: {path}")
    return path


def _load_audit(case_dir: Path) -> dict[str, Any]:
    audit_path = case_dir / "__captured__" / "audit.json"
    if not audit_path.is_file():
        raise FileNotFoundError(f"Missing captured audit.json: {audit_path}")
    data: Any = json.loads(audit_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _tile_pills(tile: AssimilationTile) -> list[tuple[str, str]]:
    cdir = _case_dir(tile.case_rel)
    audit = _load_audit(cdir)
    findings: list[dict[str, Any]] = audit.get("findings", [])
    blockers = [f for f in findings if f.get("severity") == "blocker"]

    if not audit.get("migratable", True):
        return [
            (f"{len(blockers)} BLOCKER findings", "danger"),
            ("CLI exit code 3", "danger"),
        ]

    pills: list[tuple[str, str]] = [
        (f"{len(findings)} audit findings", "primary"),
    ]
    plan_path = cdir / "__captured__" / "plan.sql"
    if plan_path.is_file():
        plan_sql = plan_path.read_text(encoding="utf-8")
        n_tx = len(_STEP_TX_RE.findall(plan_sql))
        n_post = len(_STEP_POST_RE.findall(plan_sql))
        step_txt = f"{n_tx} TX + {n_post} online steps" if n_post else f"{n_tx} TX steps"
        pills.append((step_txt, "ok"))
    elif (cdir / "__captured__" / "scaffold.py.txt").is_file():
        pills.append(("assimilated scaffold", "ok"))
    if tile.extra_pill:
        pills.append((tile.extra_pill, "warn" if tile.tone == "warn" else "ok"))
    return pills


def render_mosaic(src: Path, group: str) -> str:
    """Render a clickable Assimilation mosaic (`frameworks` or `patterns`)."""
    if group == "frameworks":
        tiles = FRAMEWORK_TILES
    elif group == "patterns":
        tiles = PATTERN_TILES
    else:
        raise KeyError(f"Unknown assimilation-mosaic group: {group!r}")

    mosaic_cls = "dorm-mosaic dorm-mosaic--four" if group == "frameworks" else "dorm-mosaic"
    lines: list[str] = [f'<div class="{mosaic_cls}" markdown="1">', ""]
    for tile in tiles:
        href = rel_link(src, DOCS_DIR / tile.doc_path)
        pills = _tile_pills(tile)
        pill_html = "".join(
            f'<span class="dorm-pill dorm-pill--{tone}">{txt}</span>' for txt, tone in pills
        )
        tile_cls = f"dorm-tile dorm-tile--{tile.tone}" if tile.tone != "primary" else "dorm-tile"
        lines.extend(
            [
                f'<article class="{tile_cls}" markdown="1">',
                f'<div class="dorm-tile__kicker">{tile.kicker}</div>',
                "",
                f"### [{tile.title}]({href}){{ .dorm-tile__link }}",
                "",
                f'<div class="dorm-tile__pills">{pill_html}</div>',
                "",
                f'<p class="dorm-tile__blurb" markdown="span">{tile.blurb}</p>',
                "",
                f'<div class="dorm-tile__cta" aria-hidden="true">{tile.cta}</div>',
                "</article>",
                "",
            ]
        )
    lines.append("</div>")
    return "\n".join(lines)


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


def _before_label(case_rel: str) -> str:
    for tile in FRAMEWORK_TILES:
        if tile.case_rel == case_rel:
            return tile.title
    return "Pure SQL DDL"


_SEV_META: frozendict[str, tuple[str, str]] = frozendict(
    {
        "blocker": ("BLOCKER", "danger"),
        "migration_required": ("MIGRATION", "primary"),
        "unmanaged": ("UNMANAGED", "warn"),
        "info": ("INFO", "muted"),
    }
)


def _render_source_part(cdir: Path) -> str:
    blocks: list[str] = []
    specs = (
        ("source.py.txt", "Original Models", "python", False),
        ("schema.sql", "PostgreSQL DDL (schema.sql)", "sql", True),
        ("seed.sql", "Live Seed Data (seed.sql)", "sql", False),
    )
    for filename, label, lang, required in specs:
        path = cdir / filename
        if required or path.is_file():
            rel = path.relative_to(REPO_ROOT).as_posix()
            blocks.append(
                _tab_block(label, _fence(lang, path.read_text(encoding="utf-8"), title=rel))
            )
    return "\n\n".join(blocks)


def _render_audit_item(finding: dict[str, Any]) -> str:
    code = escape(str(finding["code"]))
    sev_key = str(finding.get("severity", "info"))
    sev_label, sev_tone = _SEV_META.get(sev_key, (sev_key.upper(), "muted"))
    tbl = str(finding["table"]) if finding.get("table") else ""
    obj = str(finding.get("object_name", ""))
    locator = f"{tbl} · {obj}" if tbl and obj and obj != tbl else (obj or tbl or "—")
    detail = _BACKTICK_RE.sub(
        lambda m: f"<code>{m.group(1)}</code>",
        escape(str(finding.get("message", ""))),
    )
    return (
        '<li class="dorm-audit__item">'
        '<div class="dorm-audit__meta">'
        '<div class="dorm-audit__rule-line">'
        f'<span class="dorm-pill dorm-pill--{sev_tone}">{sev_label}</span>'
        f'<span class="dorm-audit__code">{code}</span>'
        "</div>"
        f'<span class="dorm-audit__target">{escape(locator)}</span>'
        "</div>"
        f'<div class="dorm-audit__detail">{detail}</div>'
        "</li>"
    )


def _render_audit_part(cdir: Path, captured: Path) -> str:
    audit = _load_audit(cdir)
    findings: list[dict[str, Any]] = audit.get("findings", [])
    migratable = bool(audit.get("migratable", True))
    status_pill = (
        '<span class="dorm-pill dorm-pill--ok">migratable · exit 0</span>'
        if migratable
        else '<span class="dorm-pill dorm-pill--danger">blocked · exit 3</span>'
    )
    counts: dict[str, int] = {}
    for finding in findings:
        sev_key = str(finding.get("severity", "info"))
        counts[sev_key] = counts.get(sev_key, 0) + 1
    summary_pills = [
        f'<span class="dorm-pill dorm-pill--{tone}">{counts[key]} {label.lower()}</span>'
        for key, (label, tone) in _SEV_META.items()
        if counts.get(key, 0) > 0
    ]
    items = [_render_audit_item(f) for f in findings]
    raw_json = (captured / "audit.json").read_text(encoding="utf-8")
    rel_audit = (captured / "audit.json").relative_to(REPO_ROOT).as_posix()
    rows = [
        '<div class="dorm-audit">',
        '<div class="dorm-audit__head">',
        f"<div>{status_pill}</div>",
        f'<div class="dorm-audit__summary">{"".join(summary_pills)}</div>',
        "</div>",
        '<ul class="dorm-audit__list">',
        *items,
        "</ul>",
        "</div>",
        "",
        '<details class="wire" markdown="1">',
        f"<summary>Inspect raw machine-readable audit JSON ({rel_audit})</summary>",
        "",
        _fence("json", raw_json),
        "",
        "</details>",
    ]
    return "\n".join(rows)


def _render_file_part(path: Path, lang: str, title_prefix: str) -> str:
    rel = path.relative_to(REPO_ROOT).as_posix()
    return _fence(lang, path.read_text(encoding="utf-8"), title=f"{title_prefix} · {rel}")


def render_case_part(src: Path, case_rel: str, part: str) -> str:
    """Render a live onboarding case part (`compare`, `source`, `audit`, `scaffold`, `plan`)."""
    _ = src
    cdir = _case_dir(case_rel)
    captured = cdir / "__captured__"

    match part:
        case "compare":
            return render_compare(cdir, _before_label(case_rel))
        case "source":
            return _render_source_part(cdir)
        case "audit":
            return _render_audit_part(cdir, captured)
        case "scaffold":
            return _render_file_part(
                captured / "scaffold.py.txt", "python", "Generated by pgdorm adopt scaffold"
            )
        case "plan":
            return _render_file_part(
                captured / "plan.sql", "sql", "Generated by pgdorm adopt plan --format sql"
            )
        case _:
            raise KeyError(f"Unknown assimilation-case part: {part!r}")
