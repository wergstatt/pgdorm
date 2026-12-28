"""Local pre-push accessibility & responsive DOM audit for the built MkDocs site (`site/`).

Runs headless Chrome (system Chrome channel via Playwright) + axe-core across every page in
`site/sitemap.xml` in Light 1440px, Dark 1440px, and Light 390px viewports in parallel browser
workers, plus targeted layout and night-shift code-theme assertions.

Usage:
    uvx --with typer --with playwright --with axe-playwright-python \
        python tools/docs_a11y_check.py
"""

import functools
import http.server
import importlib
import os
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

import typer

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = REPO_ROOT / "site"

# Upstream Material-for-MkDocs structural landmark rules outside pgdorm's own HTML.
_UPSTREAM_MATERIAL_ALLOWLIST = frozenset({"region", "landmark-unique"})
_FAIL_IMPACTS = frozenset({"critical", "serious"})
_FULL_AUDIT_TRIGGERS: tuple[str, ...] = (
    "docs/stylesheets/",
    "docs/javascripts/",
    "docs/assets/fonts/",
    "tools/docsgen/overrides/",
    "mkdocs.yml",
)
_REPRESENTATIVE_PATHS: tuple[str, ...] = (
    "/",
    "/story/",
    "/story/01_hello_dorm/",
    "/story/06_temporal_bookings/",
    "/story/09_keyset_pagination_plans/",
    "/story/20_testing_your_app/",
    "/story/field_notes_uow_and_identity_map/",
    "/story/field_notes_nested_hydration/",
    "/guide/first-shift/",
    "/guide/why-pgdorm/",
    "/guide/library-authors/",
    "/guide/cloud-postgres/",
    "/migrations/00_internship/",
    "/migrations/02_online_ddl_and_hazards/",
    "/assimilation/",
    "/benchmarks/",
    "/benchmarks/point-lookup/",
    "/backstage/architecture/",
    "/reference/",
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _AuditShard:
    mode_name: str
    scheme: str
    width: int
    height: int
    paths: tuple[str, ...]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        _ = (format, args)


def _discover_paths(site_dir: Path) -> list[str]:
    sitemap = site_dir / "sitemap.xml"
    if not sitemap.is_file():
        return ["/"]
    root = ET.fromstring(sitemap.read_text(encoding="utf-8"))
    paths: list[str] = []
    for elem in root.iter():
        if elem.tag.endswith("loc") and elem.text:
            parsed = urlparse(elem.text.strip())
            rel = parsed.path
            if rel.startswith("/pgdorm/"):
                rel = rel.removeprefix("/pgdorm")
            paths.append(rel or "/")
    return paths or ["/"]


def _start_server(site_dir: Path) -> tuple[http.server.ThreadingHTTPServer, int]:
    handler = functools.partial(_QuietHandler, directory=str(site_dir))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _collect_axe_errors(axe: Any, page: Any, mode_name: str, rel: str) -> list[str]:
    errors: list[str] = []
    res = axe.run(page)
    for v in res.response.get("violations", []):
        rule_id = str(v.get("id", ""))
        impact = str(v.get("impact", ""))
        if rule_id in _UPSTREAM_MATERIAL_ALLOWLIST:
            continue
        if impact in _FAIL_IMPACTS or rule_id in {"heading-order", "empty-table-header"}:
            targets = [", ".join(n.get("target", [])) for n in v.get("nodes", [])[:3]]
            errors.append(
                f"[{mode_name}] {rel} -> {rule_id} ({impact}, "
                f"{len(v.get('nodes', []))} node(s)): {'; '.join(targets)}"
            )
    return errors


def _check_story_code_theme(page: Any, mode_name: str) -> list[str]:
    errors: list[str] = []
    expected_bg = "rgb(243, 237, 225)" if mode_name == "light-1440" else "rgb(26, 22, 19)"
    bg = page.evaluate(
        "() => getComputedStyle(document.querySelector('.md-typeset pre > code')).backgroundColor"
    )
    if bg != expected_bg:
        errors.append(
            f"[{mode_name}] /story/01_hello_dorm/: expected code bg {expected_bg}, got {bg!r}"
        )
    if mode_name != "light-1440":
        return errors
    nav_link = page.locator("a.md-nav__link:has(.dorm-swap__tech)").first
    if nav_link.count() == 0:
        errors.append("[light-1440] /story/01_hello_dorm/: missing .dorm-swap nav link")
        return errors
    nav_link.hover()
    tech_style = nav_link.locator(".dorm-swap__tech").evaluate(
        "el => ({vis: getComputedStyle(el).visibility, op: getComputedStyle(el).opacity})"
    )
    if tech_style.get("vis") != "visible" or tech_style.get("op") != "1":
        errors.append(
            "[light-1440] /story/01_hello_dorm/: hovering .md-nav__link "
            f"did not reveal .dorm-swap__tech ({tech_style!r})"
        )
    return errors


def _check_svg_polarity_isolation(page: Any) -> list[str]:
    """Ensure dark-OS media polarity cannot leak into Day-Shift inlined diagrams."""
    page.emulate_media(color_scheme="dark")
    try:
        bg = page.evaluate(
            """() => {
                const svg = document.querySelector('svg.dorm-diagram');
                return svg ? getComputedStyle(svg).getPropertyValue('--dorm-d-bg').trim() : '';
            }"""
        )
    finally:
        page.emulate_media(color_scheme="light")
    if bg and bg.lower() not in {"#fffdf8", "rgb(255, 253, 248)"}:
        return [
            f"[light-1440/dark-os] /backstage/architecture/: inlined SVG leaked dark "
            f"--dorm-d-bg={bg!r}"
        ]
    return []


def _check_benchmarks_interactive(page: Any) -> list[str]:
    errors: list[str] = []
    if page.locator(".dorm-bbar").count() != 1:
        return ["[light-1440] /benchmarks/: expected 1 .dorm-bbar control bar"]
    if page.locator(".dorm-bchart").count() != 18:
        errors.append(
            f"[light-1440] /benchmarks/: expected 18 .dorm-bchart widgets, "
            f"got {page.locator('.dorm-bchart').count()}"
        )
    if page.locator(".dorm-tile__geo").count() != 18:
        errors.append(
            f"[light-1440] /benchmarks/: expected 18 .dorm-tile__geo badges, "
            f"got {page.locator('.dorm-tile__geo').count()}"
        )
    row = page.locator('.dorm-bchart[data-bench-scenario="point_lookup"] .b-row').first
    row.hover()
    tip_text = (
        page.locator("#dorm-btip").inner_text() if page.locator("#dorm-btip").is_visible() else ""
    )
    if "ms" not in tip_text or "RTT" not in tip_text:
        errors.append(f"[light-1440] /benchmarks/: hover tooltip missing ms/RTT ({tip_text!r})")
    chart = page.locator('.dorm-bchart[data-bench-scenario="pipeline_tx"]')
    before_1ms = chart.inner_text()
    page.locator('[data-bench-latency="10"]').click()
    at_10ms = chart.inner_text()
    if at_10ms == before_1ms:
        errors.append(f"[light-1440] /benchmarks/: 10ms switch did not update chart ({at_10ms!r})")
    page.locator('[data-bench-metric="rtts"]').click()
    if not page.locator('[data-bench-latency="1"]').is_disabled():
        errors.append("[light-1440] /benchmarks/: latency buttons stayed enabled in RTT mode")
    if "Wire Round-Trips" not in chart.inner_text():
        errors.append(
            "[light-1440] /benchmarks/: RTT mode chart missing 'Wire Round-Trips' "
            f"({chart.inner_text()!r})"
        )
    page.locator('[data-bench-metric="duration"]').click()
    page.locator('[data-bench-latency="1"]').click()
    first_order = page.locator(".dorm-mosaic > .dorm-tile .dorm-bchart").first.get_attribute(
        "data-bench-scenario"
    )
    page.locator('[data-bench-sort="lead"]').click()
    first_lead = page.locator(".dorm-mosaic > .dorm-tile .dorm-bchart").first.get_attribute(
        "data-bench-scenario"
    )
    page.locator('[data-bench-sort="tightest"]').click()
    first_tight = page.locator(".dorm-mosaic > .dorm-tile .dorm-bchart").first.get_attribute(
        "data-bench-scenario"
    )
    page.locator('[data-bench-sort="order"]').click()
    restored = page.locator(".dorm-mosaic > .dorm-tile .dorm-bchart").first.get_attribute(
        "data-bench-scenario"
    )
    if first_lead == first_tight or restored != first_order:
        errors.append(
            "[light-1440] /benchmarks/: GeoMean tile sort did not reorder/restore "
            f"(order={first_order!r}, lead={first_lead!r}, tight={first_tight!r}, "
            f"restored={restored!r})"
        )
    return errors


def _check_layout_errors(page: Any, mode_name: str, rel: str) -> list[str]:
    errors: list[str] = []
    if mode_name == "light-390":
        overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        if overflow > 1:
            errors.append(f"[light-390] {rel}: horizontal overflow {overflow}px")
    if mode_name == "light-1440" and rel.rstrip("/") == "/benchmarks":
        scrolling = page.evaluate(
            """() => [...document.querySelectorAll('.md-typeset__scrollwrap')]
            .filter(el => el.scrollWidth > el.clientWidth + 1).length"""
        )
        if scrolling > 0:
            errors.append(
                f"[light-1440] /benchmarks/: {scrolling} table(s) still scroll "
                "horizontally at 1440px"
            )
        errors.extend(_check_benchmarks_interactive(page))
    if mode_name in {"light-1440", "dark-1440"} and rel.rstrip("/") == "/story/01_hello_dorm":
        errors.extend(_check_story_code_theme(page, mode_name))
    if mode_name == "light-1440" and rel.rstrip("/") == "/backstage/architecture":
        errors.extend(_check_svg_polarity_isolation(page))
    return errors


def _build_shards(paths: list[str], workers: int) -> list[_AuditShard]:
    modes: tuple[tuple[str, str, int, int], ...] = (
        ("light-1440", "default", 1440, 900),
        ("dark-1440", "slate", 1440, 900),
        ("light-390", "default", 390, 844),
    )
    shards_per_mode = max(1, (workers + len(modes) - 1) // len(modes))
    n_shards = max(1, min(shards_per_mode, len(paths)))
    shards: list[_AuditShard] = []
    for mode_name, scheme, width, height in modes:
        for idx in range(n_shards):
            chunk = tuple(paths[idx::n_shards])
            if chunk:
                shards.append(
                    _AuditShard(
                        mode_name=mode_name,
                        scheme=scheme,
                        width=width,
                        height=height,
                        paths=chunk,
                    )
                )
    return shards


def _run_shard(base_url: str, shard: _AuditShard) -> list[str]:
    pw_mod: Any = importlib.import_module("playwright.sync_api")
    axe_mod: Any = importlib.import_module("axe_playwright_python.sync_playwright")
    axe: Any = axe_mod.Axe()

    errors: list[str] = []
    with pw_mod.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            ctx = browser.new_context(
                viewport={"width": shard.width, "height": shard.height},
                reduced_motion="reduce",
            )
            ctx.route(
                "**/*",
                lambda r: r.continue_() if r.request.url.startswith(base_url) else r.abort(),
            )
            page = ctx.new_page()
            for rel in shard.paths:
                page.goto(f"{base_url}{rel}", wait_until="load")
                page.evaluate(
                    "(s) => document.body.setAttribute('data-md-color-scheme', s)",
                    shard.scheme,
                )
                errors.extend(_collect_axe_errors(axe, page, shard.mode_name, rel))
                errors.extend(_check_layout_errors(page, shard.mode_name, rel))
            ctx.close()
        finally:
            browser.close()
    return errors


def _run_shard_args(args: tuple[str, _AuditShard]) -> list[str]:
    return _run_shard(args[0], args[1])


def _audit_site(base_url: str, paths: list[str]) -> list[str]:
    cpus = os.cpu_count() or 4
    workers = max(3, min(12, cpus))
    shards = _build_shards(paths, workers)
    errors: list[str] = []
    with ProcessPoolExecutor(max_workers=min(len(shards), workers)) as pool:
        for shard_errors in pool.map(_run_shard_args, [(base_url, s) for s in shards]):
            errors.extend(shard_errors)
    return errors


def _theme_or_layout_changed() -> bool:
    proc = subprocess.run(
        ["git", "diff", "--name-only", "origin/main"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return False
    return any(
        line.startswith(_FULL_AUDIT_TRIGGERS) or line == "mkdocs.yml"
        for line in proc.stdout.splitlines()
    )


def _select_paths(all_paths: list[str], *, full: bool) -> list[str]:
    if full:
        return all_paths
    available = set(all_paths)
    chosen = [p for p in _REPRESENTATIVE_PATHS if p in available]
    return chosen or all_paths


_APP = typer.Typer(
    name="docs_a11y_check.py",
    help="Docs a11y & responsive DOM audit.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    *,
    audit_all: Annotated[
        bool,
        typer.Option("--all", help="Audit every page in sitemap.xml."),
    ] = False,
) -> None:
    if not (SITE_DIR / "index.html").is_file():
        print("FAIL: site/index.html missing; run `mkdocs build --strict` first.", file=sys.stderr)
        raise typer.Exit(1)
    all_paths = _discover_paths(SITE_DIR)
    full_audit = audit_all or _theme_or_layout_changed()
    paths = _select_paths(all_paths, full=full_audit)
    server, port = _start_server(SITE_DIR)
    try:
        errors = _audit_site(f"http://127.0.0.1:{port}", paths)
    finally:
        server.shutdown()

    if errors:
        print(f"FAIL: docs a11y/DOM audit found {len(errors)} issue(s):", file=sys.stderr)
        for err in errors[:30]:
            print(f"  - {err}", file=sys.stderr)
        if len(errors) > 30:
            print(f"  ... and {len(errors) - 30} more", file=sys.stderr)
        raise typer.Exit(1)

    scope = "full" if full_audit else "representative"
    print(
        f"OK: {len(paths)} {scope} pages x 3 modes passed axe-core + layout + night-shift checks."
    )


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(_APP)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=_APP.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
