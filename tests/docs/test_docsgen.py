from pathlib import Path

import pytest

from docsgen import (
    art,
    bench,
    callouts,
    cli,
    comics,
    components,
    lint,
    regions,
    render,
    story,
    wire,
)
from docsgen.cast import CAST, NARRATOR, character


def test_regions_parse_replace_strip_and_unclosed() -> None:
    sample = (
        "Intro\n"
        '<!-- dorm:sql hello_dorm match="INSERT" -->\n'
        "old sql\n"
        "<!-- /dorm:sql -->\n"
        "<!-- dorm:hero -->\n"
        "old hero\n"
        "<!-- /dorm:hero -->\n"
        "<!-- dorm:comic scene=lobby -->\n"
        "<!-- dorm:nav -->\n"
    )
    found = regions.find_regions(sample)
    assert [r.kind for r in found] == ["sql", "hero"]
    assert found[0].positional == ["hello_dorm"]
    assert found[0].option("match") == "INSERT"
    assert found[0].option("missing") is None

    # `comic` is a marker (no closing tag); unclosed `nav` must be reported.
    assert regions.unclosed_markers(sample) == ["<!-- dorm:nav -->"]

    replaced = regions.replace_regions(
        sample,
        lambda r: f"NEW-{r.kind}",
        only=frozenset({"sql"}),
    )
    assert "NEW-sql" in replaced
    assert "old hero" in replaced

    stripped = regions.strip_regions(sample, frozenset({"hero"}))
    assert "old hero" not in stripped
    assert "old sql" in stripped


def test_comics_parse_validate_inline_md_and_html() -> None:
    md = (
        "<!-- dorm:comic scene=lobby -->\n"
        "> *00:05. Lobby opens.*\n"
        ">\n"
        "> **🐘 Jumbo (happy):** Hello `pgdorm` **world** & *friends* <tag>!\n"
        ">\n"
        "> **👩‍💻 Maya (worried):** Hold on!\n"
    )
    found = comics.find_comics(md)
    assert len(found) == 1
    c = found[0]
    assert c.scene == "lobby"
    assert comics.problems(c) == []
    assert c.lines[0].speaker == NARRATOR
    assert c.lines[1].speaker == "Jumbo"
    assert c.lines[1].expression == "happy"
    assert c.lines[2].speaker == "Maya"
    assert c.lines[2].expression == "worried"

    html_out = comics.render_all(md, "../")
    assert 'class="dorm-comic dorm-comic--n2"' in html_out
    assert '<figcaption class="sr-only">00:05. Lobby opens.</figcaption>' in html_out
    assert '<span class="sr-only">Jumbo: </span>Hello <code>pgdorm</code>' in html_out
    assert 'class="dorm-comic__speaker" aria-hidden="true"' in html_out
    assert "<code>pgdorm</code>" in html_out
    assert "<strong>world</strong>" in html_out
    assert "<em>friends</em>" in html_out
    assert "&lt;tag&gt;" in html_out
    assert 'src="../assets/art/cast/jumbo-happy.svg"' in html_out

    bad_md = (
        "<!-- dorm:comic -->\n"
        "> **📝 Management (happy):** Nope.\n"
        ">\n"
        "> **🦄 Unicorn (happy):** Who?\n"
    )
    bad_problems = comics.problems(comics.find_comics(bad_md)[0])
    assert "comic without scene=" in bad_problems
    assert any("has no expression" in p for p in bad_problems)
    assert any("unknown comic speaker" in p for p in bad_problems)


def test_callouts_classify_and_convert() -> None:
    assert callouts.classify("TIP", "🦛 Otis's basement: wire") == (
        "otis",
        True,
        "Otis's basement: wire",
    )
    assert callouts.classify("WARNING", "🦒 Gerald's plan") == (
        "gerald",
        False,
        "Gerald's plan",
    )
    assert callouts.classify("IMPORTANT", "Plain title") == ("info", False, "Plain title")

    md = (
        "> [!TIP]\n"
        "> **🦛 Otis's basement: RTT**\n"
        ">\n"
        "> One `Sync` per flush.\n\n"
        "> [!NOTE]\n"
        "> Plain note body.\n"
    )
    converted = callouts.to_admonitions(md)
    assert '??? otis "Otis\'s basement: RTT"' in converted
    assert "    One `Sync` per flush." in converted
    assert "!!! note\n\n    Plain note body." in converted


def test_wire_roundtrip_setup_split_and_book_render() -> None:
    flushes = [
        wire.Flush(rtts=1, statements=(wire.Stmt(sql='CREATE TABLE "t" ("t_id" BIGINT)'),)),
        wire.Flush(
            rtts=1,
            statements=(
                wire.Stmt(sql="BEGIN"),
                wire.Stmt(sql='INSERT INTO "t" VALUES ($1)', affected=2),
                wire.Stmt(sql='SELECT "t_id" FROM "t"', rows=1),
                wire.Stmt(sql="COMMIT"),
            ),
        ),
        wire.Flush(
            rtts=1,
            error="23505",
            statements=(wire.Stmt(sql='INSERT INTO "t" VALUES ($1)'),),
        ),
    ]
    text = wire.format_transcript("demo", flushes)
    parsed = wire.parse_transcript(text)
    assert parsed == flushes

    setup, rest = wire.split_setup(parsed)
    assert len(setup) == 1
    assert len(rest) == 2
    assert wire.find_statement(parsed, "SELECT") == 'SELECT "t_id" FROM "t"'
    assert wire.find_statement(parsed, "DELETE") is None

    book_sql, n_stmts, n_rtts = wire.render_book_sql("demo", parsed)
    assert n_stmts == 5
    assert n_rtts == 2
    assert "schema setup (create_all): 1 statements omitted" in book_sql
    assert "4 statements pipelined" in book_sql
    assert "SQLSTATE 23505" in book_sql


def test_wire_meta_sql_dedup_collision_and_dangling_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cat_sql = (
        "SELECT pg_class.oid, pg_class.relname\n"
        "FROM pg_catalog.pg_class\n"
        "WHERE pg_class.relkind = $1"
    )
    pgdm_sql = "SELECT version FROM _pgdm.migration_record WHERE target_schema = $1"
    create_sql = "CREATE TABLE _pgdm.migration_record (version TEXT)"
    app_sql = "SELECT id FROM core.dormitory"
    flushes = [
        wire.Flush(rtts=1, statements=(wire.Stmt(sql=create_sql),)),
        wire.Flush(
            rtts=1,
            statements=(
                wire.Stmt(sql=cat_sql, rows=3),
                wire.Stmt(sql=pgdm_sql, rows=1),
                wire.Stmt(sql=app_sql, rows=2),
            ),
        ),
        wire.Flush(
            rtts=1,
            statements=(
                wire.Stmt(sql=cat_sql, rows=4),
                wire.Stmt(sql=pgdm_sql, affected=1),
                wire.Stmt(sql=app_sql, rows=5),
            ),
        ),
    ]
    text = wire.format_transcript("dedup_demo", flushes)
    cat_digest = wire._stmt_digest(cat_sql)
    pgdm_digest = wire._stmt_digest(pgdm_sql)

    assert text.count(cat_sql) == 1
    assert text.count(pgdm_sql) == 1
    assert text.count(app_sql) == 2
    assert f"-- [1] → 4 rows · ref:{cat_digest}" in text
    assert f"-- [2] → 1 affected · ref:{pgdm_digest}" in text
    assert wire.parse_transcript(text) == flushes

    book_sql, n_stmts, n_rtts = wire.render_book_sql("dedup_demo", wire.parse_transcript(text))
    assert (n_stmts, n_rtts) == (6, 2)
    assert book_sql.count(cat_sql) == 2
    assert "ref:" not in book_sql

    # Simulated hash collision: differing meta SQL sharing a digest stays inline and lossless.
    colliding_sql = "SELECT pg_namespace.nspname FROM pg_catalog.pg_namespace"
    monkeypatch.setattr(wire, "_stmt_digest", lambda _sql: "deadbeef")
    colliding_flushes = [
        wire.Flush(
            rtts=1,
            statements=(
                wire.Stmt(sql=cat_sql, rows=1),
                wire.Stmt(sql=colliding_sql, rows=2),
                wire.Stmt(sql=cat_sql, rows=3),
                wire.Stmt(sql=colliding_sql, rows=4),
            ),
        ),
    ]
    colliding_text = wire.format_transcript("collision_demo", colliding_flushes)
    assert colliding_text.count(cat_sql) == 1
    assert colliding_text.count(colliding_sql) == 2
    assert "-- [3] → 3 rows · ref:deadbeef" in colliding_text
    assert wire.parse_transcript(colliding_text) == colliding_flushes

    dangling = (
        "-- pgdorm wire transcript · example `bad`\n"
        "-- round trips: 1\n\n"
        "-- flush · 1 RTT\n"
        "-- [1] → 1 row · ref:01234567\n"
    )
    with pytest.raises(ValueError, match="01234567"):
        wire.parse_transcript(dangling)


def test_wire_budget_ratchets_round_trips_and_statements() -> None:
    pinned_flushes = [
        wire.Flush(
            rtts=1,
            statements=(wire.Stmt(sql="SELECT 1"), wire.Stmt(sql="SELECT 2")),
        ),
        wire.Flush(rtts=1, statements=(wire.Stmt(sql="SELECT 3"),)),
    ]
    pinned = wire.format_transcript("budget_demo", pinned_flushes)

    # Empty snapshot and unchanged/lowered RTTs & statements pass.
    wire.check_wire_budget("budget_demo.py", "", pinned_flushes)
    wire.check_wire_budget("budget_demo.py", pinned, pinned_flushes)
    wire.check_wire_budget(
        "budget_demo.py",
        pinned,
        [wire.Flush(rtts=1, statements=(wire.Stmt(sql="SELECT 1"), wire.Stmt(sql="SELECT 2")))],
    )

    # Same RTTs with more statements fails unless accept_growth=True.
    more_stmts = [
        wire.Flush(
            rtts=1,
            statements=(
                wire.Stmt(sql="SELECT 1"),
                wire.Stmt(sql="SELECT 2"),
                wire.Stmt(sql="SELECT 4"),
            ),
        ),
        wire.Flush(rtts=1, statements=(wire.Stmt(sql="SELECT 3"),)),
    ]
    with pytest.raises(AssertionError, match=r"round trips 2 -> 2, statements 3 -> 4"):
        wire.check_wire_budget("budget_demo.py", pinned, more_stmts)
    wire.check_wire_budget("budget_demo.py", pinned, more_stmts, accept_growth=True)

    # Higher RTTs fails unless accept_growth=True (even with fewer statements).
    more_rtts = [
        wire.Flush(rtts=1, statements=(wire.Stmt(sql="SELECT 1"),)),
        wire.Flush(rtts=1, statements=(wire.Stmt(sql="SELECT 2"),)),
        wire.Flush(rtts=1, statements=(wire.Stmt(sql="SELECT 3"),)),
    ]
    with pytest.raises(AssertionError, match=r"round trips 2 -> 3, statements 3 -> 3"):
        wire.check_wire_budget("budget_demo.py", pinned, more_rtts)
    wire.check_wire_budget("budget_demo.py", pinned, more_rtts, accept_growth=True)


def test_components_helpers() -> None:
    assert components.site_base("") == ""
    assert components.site_base("story/01_hello_dorm/") == "../../"
    assert components.strip_site_skip("A\n<!-- site:skip -->hide<!-- /site:skip -->\nB") == "A\nB"
    assert (
        components.fix_raw_img_paths('<img src="../assets/art/cast/maya-neutral.svg">', "../../")
        == '<img src="../../assets/art/cast/maya-neutral.svg">'
    )
    rewritten = components.rewrite_repo_links(
        "See [schema](../../examples/schema.py) and [ch2](02_patch_and_returning.md)",
        "story/01_hello_dorm.md",
        "https://gitlab.com/wergstatt/pgdorm",
    )
    assert "https://gitlab.com/wergstatt/pgdorm/-/blob/main/examples/schema.py" in rewritten
    assert "(02_patch_and_returning.md)" in rewritten

    # Shift report checklist rewrite (A4), scrollwraps (A7), glossary links (A8), Material a11y (A9)
    report_html = (
        '<div class="admonition report"><p class="admonition-title">Shift report</p>'
        '<ul class="task-list"><li class="task-list-item">'
        '<label class="task-list-control"><input type="checkbox" disabled checked/>'
        '<span class="task-list-indicator"></span></label> Done</li></ul></div>'
    )
    upgraded = components.upgrade_report_checklists(report_html)
    assert 'class="dorm-done-list"' in upgraded
    assert 'type="checkbox"' not in upgraded

    wrapped = components.make_scrollwraps_focusable(
        '<h2>Summary<a class="headerlink">#</a></h2><table><tr><td>1</td></tr></table>'
        "<pre><span></span><code>x</code></pre>"
    )
    assert 'role="region" aria-label="Summary table"' in wrapped
    assert '<code tabindex="0">' in wrapped

    linked = components.link_first_glossary_abbrs(
        '<p>First <abbr title="x">RTT</abbr> and second <abbr title="x">RTTs</abbr>.</p>',
        "story/01_hello_dorm/",
        "../../",
    )
    assert linked.count('href="../../guide/glossary/#rtt"') == 1
    assert (
        components.link_first_glossary_abbrs(
            '<p><abbr title="x">RTT</abbr></p>', "guide/glossary/", "../../"
        )
        == '<p><abbr title="x">RTT</abbr></p>'
    )

    patched = components.patch_material_a11y(
        '<div data-md-component="progress" role="progressbar"></div>'
        '<div data-md-component="search" role="dialog"></div>'
    )
    assert 'aria-label="Page loading"' in patched
    assert 'aria-label="Search"' in patched


def test_story_registry_and_cast_invariants() -> None:
    paths = [p.path for p in story.PAGES]
    assert len(paths) == len(set(paths)), "Duplicate page paths in story.PAGES"
    assert story.SECTIONS == (
        "Home",
        "Get Started",
        "Feature Guides",
        "The Story",
        "Cookbook",
        "Benchmarks",
        "Adopt Existing Databases",
        "Reference",
    )
    chs = story.chapters()
    assert len(chs) == 17
    assert [c.chapter for c in chs] == [*range(1, 16), 18, 19]
    mig_chs = story.chapters(section="Feature Guides")
    assert len(mig_chs) == 8
    assert [c.chapter for c in mig_chs] == list(range(8))
    assert story.chapter_for_example("hello_dorm") == chs[0]
    fn_page = story.chapter_for_example("uow_and_identity_map")
    assert fn_page is not None
    assert fn_page.section == "Adopt Existing Databases"
    assert fn_page.group == "Field Notes · Assimilation & Design"
    prev_p, next_p = story.neighbours(chs[0])
    assert prev_p is not None
    assert prev_p.kind == "act"
    assert next_p == chs[1]
    story_index = story.page_by_path("story/index.md")
    assert story_index is not None
    assert story.neighbours(story_index)[0] is None
    epilogue = story.page_by_path("story/epilogue.md")
    assert epilogue is not None
    assert story.neighbours(epilogue)[1] is None

    assert character("Jumbo Kalahari") is not None
    assert character("Otis") is not None
    assert character("Otis the Hippo") is not None
    assert character("Gerald") is not None
    assert character("Legacy Gerald") is not None
    assert character("Ferris") is None
    assert character("Panda") is None
    assert character("Moby") is None
    assert character("unknown_person") is None
    avatars = art.avatar_files()
    assert len(avatars) == sum(len(c.expressions) for c in CAST)
    assert render.peanuts(3) == "🥜🥜🥜◌◌"


def test_lint_catches_markdown_and_svg_defects(tmp_path: Path) -> None:
    docs_root = tmp_path / "docs"
    docs_root.mkdir()
    bad_md = docs_root / "bad.md"
    bad_text = (
        "{{code: foo}}\n"
        "<!-- dorm:unknown -->\nbody\n<!-- /dorm:unknown -->\n"
        "<!-- dorm:hero -->\n"
        "See 097_hello_dorm.py here.\n"
        "![](missing.png)\n"
        '<img src="missing.png">\n'
        "[broken](nope.md)\n"
    )
    bad_md.write_text(bad_text, encoding="utf-8")

    errors = lint.check_markdown(bad_md, bad_text)
    assert any("legacy" in e for e in errors)
    assert any("unclosed region marker" in e for e in errors)
    assert any("unknown region kind" in e for e in errors)
    assert any("hardcoded numbered example filename" in e for e in errors)
    assert any("image without alt text" in e for e in errors)
    assert any("<img> without alt attribute" in e for e in errors)
    assert any("broken link nope.md" in e for e in errors)

    bad_svg = tmp_path / "sample.svg"
    bad_svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<defs><clipPath id="wrong-id"/></defs>@import url(fonts.googleapis.com)</svg>',
        encoding="utf-8",
    )
    svg_errors = lint.check_svg(bad_svg)
    assert any("missing viewBox" in e for e in svg_errors)
    assert any("fixed width/height" in e for e in svg_errors)
    assert any('needs role="img"' in e for e in svg_errors)
    assert any("must be prefixed" in e for e in svg_errors)
    assert any("external font import" in e for e in svg_errors)

    # Token contrast lint catches low-contrast custom pairs and passes on repo tokens.css
    assert lint.check_token_contrast() == []

    # OpenGraph social-card.png is explicitly allowlisted; other rasters remain forbidden.
    brand_dir = docs_root / "assets" / "art" / "brand"
    brand_dir.mkdir(parents=True)
    (brand_dir / "social-card.png").write_bytes(b"\x89PNG")
    assert lint.check_no_rasters(docs_root) == []
    (brand_dir / "stray.png").write_bytes(b"\x89PNG")
    assert any("stray.png" in e for e in lint.check_no_rasters(docs_root))
    bad_css = tmp_path / "tokens.css"
    bad_css.write_text(
        '[data-md-color-scheme="default"] { --dorm-ink: #cccccc; --dorm-paper: #ffffff; }\n'
        '[data-md-color-scheme="slate"] { --dorm-ink: #222222; --dorm-paper: #0b0e17; }\n',
        encoding="utf-8",
    )
    contrast_errors = lint.check_token_contrast(bad_css)
    assert any("WCAG AA" in e for e in contrast_errors)


def test_docsgen_cli_invalid_command() -> None:
    assert cli.main(["bogus"]) == 2


def test_bench_renders_tables_and_valid_svgs(tmp_path: Path) -> None:
    def _adapter_block(rtts: int, instr: int, bpr: float, shapes: int) -> dict[str, object]:
        work = {
            "instructions_median": instr,
            "instructions_iqr": instr // 20,
            "cycles_median": instr // 4,
            "cpu_ms_median": 1.5,
            "wall_ms_median": 2.0,
            "wall_ms_iqr": 0.2,
            "repeats": 3,
        }
        mem = {
            "retained_py_bytes": int(bpr * 100),
            "retained_bytes_per_row": bpr,
            "peak_py_bytes": int(bpr * 120),
            "phys_delta_bytes": 65536,
        }
        w = {"rtts": rtts, "bytes_tx": 2048, "bytes_rx": 4096}
        return {
            "pipeline_tx": {"work": work, "memory": mem, "wire": w},
            "bulk_insert": {
                "work": work,
                "memory": mem,
                "wire": w,
                "plan_hygiene": {
                    "batch_sizes": [10, 20],
                    "insert_sql_shapes": shapes,
                    "in_list_sizes": [3, 10],
                    "in_sql_shapes": shapes,
                },
            },
            "bulk_read_oltp": {"work": work, "memory": mem, "wire": w},
            "bulk_update": {"work": work, "memory": mem, "wire": w},
            "keyset_pagination": {
                "work": work,
                "memory": mem,
                "wire": w,
                "prepared_variant": {"work": work, "memory": mem, "wire": w},
            },
            "rich_types_codec": {"work": work, "memory": mem, "wire": w},
            "staging_merge": {"work": work, "memory": mem, "wire": w},
        }

    sample = {
        "schema_version": 1,
        "generated_at": "2026-11-28T12:00:00+00:00",
        "environment": {
            "os": "Darwin 24.0",
            "arch": "arm64",
            "cpu": "Apple M1 Pro",
            "cpu_cores": 10,
            "ram_gb": 32,
            "python": "3.15.2",
            "postgresql": "18.7",
            "hw_counters": True,
            "vcs_revision": "abc/123",
        },
        "scale": {
            "name": "full",
            "oltp_rows": 10_000,
            "bulk_update_rows": 2_000,
            "keyset_pages": 10,
            "keyset_page_size": 50,
            "rich_rows": 2_000,
            "json_rows": 2_000,
            "split_parents": 200,
            "split_children_per_parent": 10,
            "merge_initial": 2_000,
            "merge_updates": 1_000,
            "merge_inserts": 1_000,
            "batch_sizes": [10, 37, 100, 250, 500],
            "in_list_sizes": [3, 17, 50, 120, 300],
            "warmup": 3,
            "repeats": 11,
        },
        "adapter_order": ["pgdorm", "sqlalchemy"],
        "scenario_order": [
            "pipeline_tx",
            "bulk_insert",
            "bulk_update",
            "bulk_read_oltp",
            "keyset_pagination",
            "staging_merge",
            "rich_types_codec",
        ],
        "adapters": {
            "pgdorm": {
                "name": "pgdorm",
                "label": "pgdorm",
                "driver": "psycopg[binary]",
                "sync_orm": False,
                "version": "0.1.0",
                "scenarios": _adapter_block(1, 2_000_000, 360.0, 1),
            },
            "sqlalchemy": {
                "name": "sqlalchemy",
                "label": "SQLAlchemy 2",
                "driver": "asyncpg",
                "sync_orm": False,
                "version": "2.1.9",
                "scenarios": _adapter_block(4, 12_000_000, 1900.0, 5),
            },
        },
    }

    for section in (
        "meta",
        "summary",
        "pipeline_tx",
        "bulk_insert",
        "bulk_update",
        "bulk_read_oltp",
        "keyset_pagination",
        "staging_merge",
        "rich_types_codec",
    ):
        md = bench.render_section(section, sample)
        assert "pgdorm" in md

    charts = bench.chart_files(sample)
    assert len(charts) == 7
    for dest, svg in charts.items():
        tmp_svg = tmp_path / dest.name
        tmp_svg.write_text(svg, encoding="utf-8")
        assert lint.check_svg(tmp_svg) == []

    assert bench.render_value("pipeline_tx.pgdorm.instr", sample) == "2.0M"
    assert bench.render_value("pipeline_tx.pgdorm.rtts", sample) == "1"
    assert bench.render_value("pipeline_tx.peers.rtts_range", sample) == "4"
    assert bench.render_value("meta.pipeline_iqr_max_pct", sample) == "5.0%"

    from docsgen import bench_grid

    bar = bench_grid.toolbar_html()
    assert 'data-bench-sort="order"' in bar
    assert 'data-bench-sort="lead"' in bar
    assert 'data-bench-sort="tightest"' in bar
    assert "dorm-bbar__sort" in bar


def test_bench_stacked_server_instructions_hatch_svg(tmp_path: Path) -> None:
    single = bench.render_single_chart(
        bench.ChartSpec(
            aria_label="Stacked CPU test",
            title="Stacked Client + PG Server",
            subtitle="Test chart",
            footer="Test footer",
            id_prefix="bench-api-json",
        ),
        [
            bench.BarRow(
                label="pgdorm (pool.json)",
                value=15_000_000.0,
                server_value=9_000_000.0,
                value_text="15.0M (6.0M+9.0M)",
                tone="fast",
            ),
            bench.BarRow(
                label="pgdorm (server JSON)",
                value=12_000_000.0,
                server_value=10_000_000.0,
                value_text="12.0M (2.0M+10.0M)",
                tone="pgdorm",
            ),
        ],
    )
    assert '<pattern id="bench-api-json-hatch-fast"' in single
    assert '<clipPath id="bench-api-json-clip-0">' in single
    assert ">Client</text>" in single
    assert ">PG Server</text>" in single
    svg_path = tmp_path / "bench-api-json.svg"
    svg_path.write_text(single, encoding="utf-8")
    assert lint.check_svg(svg_path) == []

    dual = bench.render_dual_chart(
        bench.ChartSpec(
            aria_label="Stacked Dual CPU test",
            title="Stacked Dual",
            subtitle="Test dual",
            footer="Test footer",
            id_prefix="bench-oltp-read",
        ),
        [
            bench.DualBarRow(
                label="pgdorm",
                left_value=10_000_000.0,
                left_server_value=4_000_000.0,
                left_text="10.0M (6.0M+4.0M)",
                right_value=360.0,
                right_text="360 B/row",
                tone="pgdorm",
            ),
        ],
        left_heading="Total CPU",
        right_heading="Heap",
    )
    assert '<pattern id="bench-oltp-read-hatch-pgdorm"' in dual
    assert '<clipPath id="bench-oltp-read-clip-l-0">' in dual
    dual_path = tmp_path / "bench-oltp-read.svg"
    dual_path.write_text(dual, encoding="utf-8")
    assert lint.check_svg(dual_path) == []


def test_urls_slugify_strips_attr_list_blocks() -> None:
    from docsgen import urls

    assert (
        urls.slugify_heading("[Multi-Statement Transaction](pipeline-tx.md){ .dorm-tile__link }")
        == "multi-statement-transaction"
    )
    assert (
        urls.slugify_heading("PG 19 ON CONFLICT DO SELECT { #custom .cls }")
        == "pg-19-on-conflict-do-select"
    )
    assert urls.slugify_heading("Plain `code` Heading") == "plain-code-heading"


def test_render_wire_singular_and_plural(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = render.Ctx(src=Path("docs/story/01_hello_dorm.md"), page=None)
    region = regions.find_regions("<!-- dorm:wire demo -->\n<!-- /dorm:wire -->")[0]
    monkeypatch.setattr(wire, "load", lambda _slug: [wire.Flush(rtts=1, statements=())])
    monkeypatch.setattr(wire, "render_book_sql", lambda _s, _f: ("SELECT 1;", 1, 1))
    one = render.render_wire(ctx, region)
    assert "1 statement in 1 round trip (" in one

    monkeypatch.setattr(wire, "render_book_sql", lambda _s, _f: ("SELECT 1;\nSELECT 2;", 2, 3))
    many = render.render_wire(ctx, region)
    assert "2 statements in 3 round trips (" in many


def test_llms_txt_includes_missing_guides_and_adopt_section() -> None:
    from docsgen import mkdocs_hooks

    txt = mkdocs_hooks.render_llms_txt("https://pgdorm.wergstatt.eu")
    assert "## Adopt Existing Databases" in txt
    assert "guide/codegraph.md" in txt
    assert "guide/rbac-and-rls.md" in txt
    assert "guide/extensions-and-jsonb.md" in txt
    assert "guide/stability-and-semver.md" in txt
    assert "Benchmarks — What Specialization Buys" in txt
    adopt_block = txt.split("## Adopt Existing Databases", 1)[1].split("## ", 1)[0]
    assert "assimilation/index.md" in adopt_block
    assert "guide/porting-existing-apps.md" in adopt_block
    assert "guide/coming-from-other-orms.md" in adopt_block


def test_patch_and_returning_expect_comments_match_print_lines() -> None:
    ex_path = Path(__file__).resolve().parents[2] / "examples" / "patch_and_returning.py"
    lines = ex_path.read_text(encoding="utf-8").splitlines()
    checked = 0
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped.startswith("# => "):
            continue
        expected_prefix = stripped.removeprefix("# => ").split(":", 1)[0]
        prev = lines[idx - 1].lstrip()
        assert prev.startswith("print("), f"line {idx + 1}: expected print() before # =>"
        if ":" in stripped.removeprefix("# => "):
            assert expected_prefix in prev, (
                f"line {idx + 1}: # => prefix {expected_prefix!r} does not match {prev!r}"
            )
        checked += 1
    assert checked == 7
