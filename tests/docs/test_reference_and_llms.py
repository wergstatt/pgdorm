"""Unit tests for `.dorm-swap`, SVG a11y, zero-raster, `.md` twins, `urls`, and reference checks."""

import html
import importlib
import json
import re
from pathlib import Path

import pytest

import pgdorm.testing as pgdt
from docsgen import (
    bench_charts,
    bench_interactive,
    code_fence_check,
    components,
    lint,
    mkdocs_hooks,
    reference_check,
    sync,
    urls,
)
from docsgen.story import page_by_path

pytestmark = pytest.mark.unit


def test_testing_module_all_is_explicit_and_sorted() -> None:
    expected = [
        "PG18_IMAGE",
        "PG19_IMAGE",
        "Factory",
        "Matcher",
        "PgContainerInfo",
        "SnapshotValue",
        "SqlBranch",
        "SqlBranchKind",
        "SqlCallsite",
        "SqlCoverageConfig",
        "SqlCoverageRecorder",
        "SqlCoverageReport",
        "SqlQueryCoverage",
        "TemplateDatabase",
        "TestDB",
        "VetReport",
        "VetViolation",
        "any_of",
        "anything",
        "assert_compiles",
        "assert_matches",
        "assert_rls_coverage",
        "assert_sql_cov",
        "assert_wire",
        "build",
        "compile_query",
        "contains",
        "create",
        "discover_queries",
        "each",
        "ge",
        "gt",
        "has_length",
        "inspect_coverage",
        "instance_of",
        "is_",
        "isolated_db",
        "le",
        "lt",
        "make_db_fixtures",
        "make_factory",
        "make_syrupy_extension",
        "matching",
        "ne",
        "normalize_sql_for_docs",
        "not_none",
        "postgres_container",
        "reset_tables",
        "sql_coverage",
        "unordered",
        "vet_plans",
    ]
    assert pgdt.__all__ == expected
    assert pgdt.__all__ == sorted(
        pgdt.__all__,
        key=lambda name: (0 if name.isupper() else 1 if name[:1].isupper() else 2, name),
    )


def test_swap_nav_links_wraps_story_chapters_and_sets_wcag_aria_label() -> None:
    sample = (
        '<a href="../08_transactions_locks_queue/" class="md-nav__link">'
        '\n  <span class="md-ellipsis">\n    8 · The 3 AM Task Board\n  </span>\n</a>'
        '<a href="../act2/" class="md-nav__link">'
        '\n  <span class="md-ellipsis">\n'
        "    Act II · Relational Modeling, Concurrency &amp; Queues\n  </span>\n</a>"
    )
    out = components.swap_nav_links(sample)
    assert '<span class="dorm-swap">' in out
    assert '<span class="dorm-swap__story">8 · The 3 AM Task Board</span>' in out
    assert '<span class="dorm-swap__tech">8 · Locks, SKIP LOCKED &amp; NOTIFY</span>' in out
    assert 'aria-label="8 · The 3 AM Task Board — Locks, SKIP LOCKED &amp; NOTIFY"' in out
    assert '<span class="dorm-swap__tech">Act II · Joins, Temporal Keys &amp; Locks</span>' in out


def test_pager_md_emits_dorm_swap_for_story_chapters() -> None:
    ch8 = page_by_path("story/08_transactions_locks_queue.md")
    assert ch8 is not None
    rendered = components.pager_md(ch8)
    assert '<span class="dorm-swap">' in rendered
    assert "dorm-swap__story" in rendered
    assert "dorm-swap__tech" in rendered


def test_bench_charts_svg_has_title_desc_role_and_no_double_escape() -> None:
    svg = bench_charts.render_single_chart(
        bench_charts.ChartSpec(
            aria_label="Client &amp; Server Latency",
            title="Client &amp; Server",
            subtitle="Lower is better &amp; faster",
            footer="PG 18+",
            id_prefix="test-chart",
        ),
        [bench_charts.BarRow(label="pgdorm", value=1.0, value_text="1.0 ms", tone="pgdorm")],
    )
    assert 'role="img"' in svg
    assert "<title>Client &amp; Server</title>" in svg
    assert "<desc>Lower is better &amp; faster</desc>" in svg
    assert 'aria-label="Client &amp; Server Latency"' in svg
    assert "&amp;amp;" not in svg


def test_inline_diagrams_does_not_double_escape_entities() -> None:
    sample = (
        '<img alt="Bulk Insert &amp; Plan Hygiene benchmark chart" '
        'src="../assets/art/diagrams/bench-bulk-insert.svg" />'
    )
    out = components.inline_diagrams(sample)
    assert 'aria-label="Bulk Insert &amp; Plan Hygiene benchmark chart"' in out
    assert "&amp;amp;" not in out


def test_inline_erds_wraps_figure_preserves_open_link_and_namespaces_ids() -> None:
    sample = (
        '<p><a href="../../assets/erd/schema_intern_1.svg">'
        '<img alt="Act 1 &amp; Step 1 ERD" src="../../assets/erd/schema_intern_1.svg" />'
        "</a></p>\n"
        '<p><a href="../../assets/erd/schema_intern_1.svg">'
        '<img alt="Second copy" src="../../assets/erd/schema_intern_1.svg" />'
        "</a></p>"
    )
    out = components.inline_erds(sample)
    assert out.count('<figure class="dorm-erd">') == 2
    assert out.count("Open full SVG ↗</a>") == 2
    assert 'class="pgdorm-erd dorm-erd__svg"' in out
    assert 'aria-label="Act 1 &amp; Step 1 ERD"' in out
    assert "&amp;amp;" not in out
    assert "-p1-shadow" in out
    assert "-p2-shadow" in out
    assert "<p><figure" not in out


def test_on_post_build_writes_llms_twins_and_removes_favicon_in_tmp_site_dir(
    tmp_path: Path,
) -> None:
    favicon = tmp_path / "assets" / "images" / "favicon.png"
    favicon.parent.mkdir(parents=True)
    favicon.write_bytes(b"\x89PNG")

    mkdocs_hooks.on_post_build(
        config={"site_dir": str(tmp_path), "site_url": "https://pgdorm.wergstatt.eu/"}
    )

    assert not favicon.exists()
    assert (tmp_path / "guide" / "library-authors.md").is_file()
    assert (tmp_path / "guide" / "when-not-to-use.md").is_file()

    llms_txt = (tmp_path / "llms.txt").read_text(encoding="utf-8")
    assert llms_txt.startswith("# pgdorm\n")
    assert "## Quick Orientation" in llms_txt
    assert "## Cookbook" in llms_txt
    assert "## Optional" in llms_txt
    assert "https://pgdorm.wergstatt.eu/guide/first-shift.md" in llms_txt
    assert "https://pgdorm.wergstatt.eu/guide/when-not-to-use.md" in llms_txt
    assert "https://pgdorm.wergstatt.eu/guide/glossary.md" in llms_txt
    assert "https://pgdorm.wergstatt.eu/migrations/index.md" in llms_txt
    assert "https://pgdorm.wergstatt.eu/cookbook/fastapi_nested_endpoints.md" in llms_txt
    assert "https://pgdorm.wergstatt.eu/story/field_notes_nested_hydration.md" in llms_txt
    assert "https://pgdorm.wergstatt.eu/reference/models-and-types.md" in llms_txt
    assert "https://pgdorm.wergstatt.eu/llms-full.txt" in llms_txt
    # Every Markdown twin linked in llms.txt must exist in site_dir.
    linked_mds = re.findall(r"https://pgdorm\.wergstatt\.eu/([^\s)]+\.md)", llms_txt)
    assert linked_mds
    for rel in linked_mds:
        assert (tmp_path / rel).is_file(), f"llms.txt links missing twin {rel}"

    # site/index.md must retain the full landing overview instead of being gutted by site:skip.
    index_md = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert index_md.startswith("# pgdorm")
    assert "<!-- site:skip -->" not in index_md
    assert "<!-- dorm:nav -->" not in index_md
    assert "### 1:N .include() &amp; FastAPI" in index_md

    # Real story comics (marker-only, no closing tag) must be stripped from .md twins.
    ch1_md = (tmp_path / "story" / "01_hello_dorm.md").read_text(encoding="utf-8")
    assert "Good evening! Jumbo Kalahari" not in ch1_md
    assert "<!-- dorm:comic" not in ch1_md
    assert "](../../examples/" not in ch1_md

    llms_full = (tmp_path / "llms-full.txt").read_text(encoding="utf-8")
    assert "## Contents" in llms_full
    assert "<!-- source: guide/first-shift.md -->" in llms_full
    assert "<!-- source: guide/house-rules-and-errors.md -->" in llms_full
    assert "<!-- source: guide/when-not-to-use.md -->" in llms_full
    assert "<!-- source: guide/glossary.md -->" in llms_full
    assert "<!-- source: reference/models-and-types.md -->" in llms_full
    assert "<!-- dorm:comic" not in llms_full
    assert "<svg" not in llms_full
    assert "](../" not in llms_full
    assert "](../../" not in llms_full

    robots = (tmp_path / "robots.txt").read_text(encoding="utf-8")
    assert "Sitemap: https://pgdorm.wergstatt.eu/sitemap.xml" in robots
    assert "llms.txt" in robots


def test_check_no_rasters_detects_png_in_docs_and_site(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    site_dir = tmp_path / "site"
    docs_dir.mkdir()
    site_dir.mkdir()
    assert lint.check_no_rasters(docs_dir, site_dir) == []

    (docs_dir / "bad.png").write_bytes(b"\x89PNG")
    (site_dir / "favicon.ico").write_bytes(b"ico")
    errors = lint.check_no_rasters(docs_dir, site_dir)
    assert len(errors) == 2
    assert any("bad.png" in e for e in errors)
    assert any("favicon.ico" in e for e in errors)


def test_strip_markdown_twin_strips_comics_markers_and_svgs() -> None:
    raw = (
        "# Heading\n\n"
        "<!-- dorm:comic scene=lobby -->\n"
        "> *00:05. Lobby opens.*\n"
        ">\n"
        "> **🐘 Jumbo (happy):** Hi!\n\n"
        "<!-- dorm:comic -->\nLegacy: Hi\n<!-- /dorm:comic -->\n\n"
        '<div class="dorm-progress" data-track="story"></div>\n'
        '<div class="dorm-flow"><div class="dorm-flow__steps"><div>x</div></div></div>\n'
        '<details class="contender" data-label="Sample" markdown="1">\n'
        "<summary>Sample</summary>\n\nInner text.\n\n</details>\n\n"
        "<!-- dorm:test-code x#y -->\n"
        '<svg viewBox="0 0 10 10"><rect/></svg>\n\n'
        "## `Foo` { #Foo }\n\n"
        "See [script](../../examples/hello_dorm.py) and [other](../guide/why-pgdorm.md).\n\n"
        "Real content.\n"
    )
    cleaned = mkdocs_hooks.strip_markdown_twin(
        raw,
        src_path="story/01_hello_dorm.md",
        repo_url="https://gitlab.com/wergstatt/pgdorm",
        site_url="https://pgdorm.wergstatt.eu/",
    )
    assert "Jumbo" not in cleaned
    assert "Legacy" not in cleaned
    assert "dorm-progress" not in cleaned
    assert "dorm-flow" not in cleaned
    assert "<!-- dorm:" not in cleaned
    assert "<svg" not in cleaned
    assert "### Sample" in cleaned
    assert "Inner text." in cleaned
    assert "## `Foo`" in cleaned
    assert "{ #Foo }" not in cleaned
    assert "https://gitlab.com/wergstatt/pgdorm/-/blob/main/examples/hello_dorm.py" in cleaned
    assert "https://pgdorm.wergstatt.eu/guide/why-pgdorm.md" in cleaned
    assert "Real content." in cleaned


def test_urls_manifest_and_redirect_emitter(tmp_path: Path) -> None:
    md = "# Hello World\n```python\n# Not a heading\n```\n## `Foo` Bar\n"
    anchors = urls.extract_headings(md)
    assert anchors == ["hello-world", "foo-bar"]

    redirects_toml = tmp_path / "redirects.toml"
    redirects_toml.write_text('[redirects]\n"/old/path/" = "/new/path/"\n', encoding="utf-8")
    site_dir = tmp_path / "site"
    emitted = urls.emit_redirects(site_dir, redirects_toml)
    assert len(emitted) == 1
    html_out = (site_dir / "old" / "path" / "index.html").read_text(encoding="utf-8")
    assert 'http-equiv="refresh" content="0; url=/new/path/"' in html_out
    assert '<link rel="canonical" href="/new/path/">' in html_out


def test_reference_check_skips_when_index_absent(tmp_path: Path) -> None:
    assert reference_check.check_reference(tmp_path / "reference") == []


def test_collect_public_exports_matches_runtime_dunder_all() -> None:
    ast_exports = reference_check.collect_public_exports()
    runtime_exports = {
        mod_name: set(getattr(importlib.import_module(mod_name), "__all__", ()))
        for mod_name in reference_check.EXPORT_MODULES
    }
    assert ast_exports == runtime_exports


def test_reference_check_bidirectional_exports_cli_backlinks_and_signatures(
    tmp_path: Path,
) -> None:
    ref_dir = tmp_path / "reference"
    ref_dir.mkdir()
    (ref_dir / "index.md").write_text("# Reference\n", encoding="utf-8")
    (ref_dir / "core.md").write_text(
        "# Core\n\n"
        '<a id="Table"></a>\n'
        "### `Table`\n\n"
        '<a id="GhostSymbol"></a>\n'
        '```python title="signature"\n'
        "def bad_sig(:\n"
        "```\n",
        encoding="utf-8",
    )
    (ref_dir / "cli.md").write_text(
        "# CLI\n\nSee [Online Migrations](../story/19_online_migrations.md).\n\n"
        "Subcommand: `plan` with `--dsn`.\n",
        encoding="utf-8",
    )

    errors = reference_check.check_reference(
        ref_dir,
        exports={"pgdorm": {"Table", "Pool"}},
        cli_surface=({"plan", "apply"}, {"--dsn", "--dry-run"}),
    )
    assert any("pgdorm.Pool" in e for e in errors)
    assert any("GhostSymbol" in e for e in errors)
    assert any("`apply`" in e for e in errors)
    assert any("`--dry-run`" in e for e in errors)
    assert any("core.md: missing backlink" in e for e in errors)
    assert any("core.md: signature block #1" in e for e in errors)


def test_check_no_unlinked_python_rejects_unwrapped_fences_and_bad_foreign(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "guide.md"

    unwrapped = "# Guide\n\n```python\nx = 1\n```\n\n> ```py\n> y = 2\n> ```\n"
    errors = code_fence_check.check_no_unlinked_python(doc, unwrapped)
    assert len(errors) == 2
    assert all("unlinked Python code fence" in e for e in errors)

    no_reason = "<!-- dorm:foreign -->\n```python\nimport psycopg\n```\n<!-- /dorm:foreign -->\n"
    errors = code_fence_check.check_no_unlinked_python(doc, no_reason)
    assert any("requires a non-empty reason" in e for e in errors)

    pgdorm_in_foreign = (
        '<!-- dorm:foreign reason="third-party comparison" -->\n'
        "```python\n"
        "import pgdorm as pgd\n"
        "q = pgd.select(User)\n"
        "```\n"
        "<!-- /dorm:foreign -->\n"
    )
    errors = code_fence_check.check_no_unlinked_python(doc, pgdorm_in_foreign)
    assert any("must not reference pgdorm or pgd.*" in e for e in errors)


def test_dorm_sig_and_test_code_sync_and_pass_fence_check(tmp_path: Path) -> None:
    doc = tmp_path / "synced.md"
    raw = (
        "<!-- dorm:sig pgdorm:select -->\n"
        "<!-- /dorm:sig -->\n\n"
        "<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#cloud_neon -->\n"
        "<!-- /dorm:test-code -->\n\n"
        "<!-- dorm:test-code "
        "tests/integration/docs/test_doc_quickstart_and_library.py#home_sql_cov_showcase "
        'title="test_loyalty.py" -->\n'
        "<!-- /dorm:test-code -->\n"
    )
    rendered = sync.render_text(doc, raw)
    assert '```python title="signature"' in rendered
    assert "def select(" in rendered
    assert '```python title="tests/unit/docs/test_doc_guide_snippets.py' in rendered
    assert '```python title="test_loyalty.py" hl_lines="' in rendered
    assert code_fence_check.check_no_unlinked_python(doc, rendered) == []


def test_fmt_duration_ms_and_three_part_interactive_bench_ui() -> None:
    assert bench_charts.fmt_duration_ms(0.0) == "0 ms"
    assert bench_charts.fmt_duration_ms(0.0164) == "0.016 ms"
    assert bench_charts.fmt_duration_ms(0.774) == "0.77 ms"
    assert bench_charts.fmt_duration_ms(23.44) == "23.4 ms"
    assert bench_charts.fmt_duration_ms(145.6) == "146 ms"

    svg = bench_charts.render_single_chart(
        bench_charts.ChartSpec(
            aria_label="Point Lookup",
            title="Point Lookup",
            subtitle="Duration @ 1 ms",
            footer="Hover bars",
            id_prefix="bench-point-lookup",
            show_values=False,
            axis_unit="ms",
        ),
        [
            bench_charts.BarRow(
                label="pgdorm",
                value=1.77,
                server_value=0.12,
                network_value=1.0,
                value_text="1.77 ms",
                tone="pgdorm",
                tooltip="pgdorm: 1.77 ms",
            )
        ],
    )
    assert "bench-point-lookup-hatch-pgdorm" in svg
    assert "bench-point-lookup-dots-pgdorm" in svg
    assert '<text x="732.0"' in svg
    assert "1.77 ms" in svg

    sample_html = svg.replace("<svg ", '<svg class="dorm-diagram" ', 1)
    enhanced = bench_interactive.inject_bench_ui(sample_html, "benchmarks/point-lookup/")
    assert 'class="dorm-bbar"' in enhanced
    assert 'data-bench-metric="memory"' in enhanced
    assert 'data-bench-scenario="point_lookup"' in enhanced
    assert '<template id="dorm-bench-data">' in enhanced
    assert '<script type="application/json"' not in enhanced
    assert 'id="dorm-btip"' in enhanced
    tpl_match = re.search(
        r'<template id="dorm-bench-data">(.*?)</template>', enhanced, flags=re.DOTALL
    )
    assert tpl_match is not None
    parsed_payload = json.loads(html.unescape(tpl_match.group(1)))
    assert "point_lookup" in parsed_payload
    rows_by_lbl = {r["label"]: r for r in parsed_payload["point_lookup"]["rows"]}
    assert rows_by_lbl["pgdorm"]["peak_py_bytes"] > 0
    assert rows_by_lbl["pgdorm"]["has_py_heap"] is True
    if "SeaORM (Rust)" in rows_by_lbl:
        assert rows_by_lbl["SeaORM (Rust)"]["has_py_heap"] is False
    assert bench_interactive.inject_bench_ui(sample_html, "guide/first-shift/") == sample_html
