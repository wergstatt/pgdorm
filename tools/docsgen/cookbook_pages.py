"""Registry entries for the problem-first Cookbook track (`docs/cookbook/**`)."""

from docsgen.story_types import Page

COOKBOOK_PAGES: tuple[Page, ...] = (
    Page(
        path="cookbook/index.md",
        title="Cookbook — Problem-First PostgreSQL Recipes",
        nav="Cookbook",
        kind="guide",
        section="Cookbook",
        description=(
            "Self-contained, live-verified PostgreSQL recipes solving real production "
            "problems with pgdorm."
        ),
    ),
    Page(
        path="cookbook/disputed_folio_archival.md",
        title="Disputed Folio Archival & Audit Trail",
        nav="Disputed Folio Archival",
        kind="guide",
        section="Cookbook",
        example="cookbook_disputed_folio_archival",
        wire=True,
        description=(
            "Soft-archive and audit disputed guest folios without breaking FK integrity using "
            "select_except, INSERT ... SELECT RETURNING, append-only triggers, and views."
        ),
    ),
    Page(
        path="cookbook/rolling_blue_green_deploy.md",
        title="Rolling Blue/Green Deploy & Object Mirror",
        nav="Rolling Blue/Green Deploy",
        kind="guide",
        section="Cookbook",
        example="cookbook_rolling_blue_green_deploy",
        wire=True,
        description=(
            "Zero-downtime expand/contract migrations across rolling blue/green pods with "
            "allow_newer_migrations=True and canonical SQL object mirror verification."
        ),
    ),
    Page(
        path="cookbook/occupancy_gaps_and_windows.md",
        title="Occupancy Gaps, Islands & Revenue Percentiles",
        nav="Occupancy Gaps & Percentiles",
        kind="guide",
        section="Cookbook",
        example="cookbook_occupancy_gaps_and_windows",
        wire=True,
        description=(
            "Compute room-occupancy gaps, islands, running totals, and revenue percentiles "
            "in 1 RTT with lag, lead, dense_rank, range_between, and percentile_disc."
        ),
    ),
)
