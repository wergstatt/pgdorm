from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.relations.links.schema import Member, Project, ProjectMembership, Role


async def test_ternary_link_auto_index_dedup_and_chained_using_joins(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Member, Project, Role, ProjectMembership)

    # Verify leftmost-prefix dedup in live PG 18 `pg_indexes`:
    # `(tenant_id, user_id)` is covered by PK `(tenant_id, user_id, project_id, role_id)` so NO
    # redundant index is created, while `(tenant_id, project_id)` & `(tenant_id, role_id)` ARE!
    idx_rows = await pg_db.query_raw(t"""
        SELECT indexname
        FROM pg_indexes
        WHERE schemaname = {pg_db.schema}
          AND tablename = 'project_memberships'
        ORDER BY indexname
    """)
    idx_names = [r[0] for r in idx_rows]
    assert idx_names == [
        "idx_project_memberships_tenant_id_project_id",
        "idx_project_memberships_tenant_id_role_id",
        "project_memberships_pkey",
    ]

    await pg_db.all(
        pg.insert_many(
            Member,
            [
                Member(tenant_id=1, user_id=10, email="alice@acme.io"),
                Member(tenant_id=1, user_id=20, email="bob@acme.io"),
            ],
        ).returning(Member)
    )
    await pg_db.one(
        pg.insert(Project)
        .values(Project(tenant_id=1, project_id=100, slug="core"))
        .returning(Project)
    )
    await pg_db.all(
        pg.insert_many(
            Role,
            [
                Role(tenant_id=1, role_id=1, name="owner"),
                Role(tenant_id=1, role_id=2, name="reviewer"),
            ],
        ).returning(Role)
    )
    await pg_db.all(
        pg.insert_many(
            ProjectMembership,
            [
                ProjectMembership(tenant_id=1, user_id=10, project_id=100, role_id=1),
                ProjectMembership(tenant_id=1, user_id=20, project_id=100, role_id=2),
            ],
        ).returning(ProjectMembership)
    )

    # Chained 4-table natural-key `JOIN ... USING (...)` with strict `require_using=True`!
    q_roster = (
        pg.select(ProjectMembership)
        .join(Member, require_using=True)
        .join(Project, require_using=True)
        .join(Role, require_using=True)
        .columns(Project.slug, Member.email, Role.name)
        .where((ProjectMembership.tenant_id == 1) & (ProjectMembership.project_id == 100))
        .order_by(Member.user_id.asc())
        .tag("links.project_roster")
    )
    roster = await pg_db.all(q_roster)
    assert roster == pg_snapshot(name="ternary_project_roster")

    plan_roster = await pg_db.explain(q_roster, disable_seqscan=True)
    plan_roster.assert_no_seq_scan()
    # Every table in the 4-way USING join uses an index (zero Seq Scans!)
    plan_roster.assert_uses_index("members_pkey")
    plan_roster.assert_uses_index("projects_pkey")
    plan_roster.assert_uses_index("roles_pkey")

    # Querying by the non-PK-prefix composite FK `(tenant_id, project_id)` directly:
    q_by_project = (
        pg.select(ProjectMembership)
        .where((ProjectMembership.tenant_id == 1) & (ProjectMembership.project_id == 100))
        .tag("links.memberships_by_project")
    )
    plan_by_project = await pg_db.explain(q_by_project, disable_seqscan=True)
    plan_by_project.assert_no_seq_scan()
    assert any(
        idx in plan_by_project.index_names
        for idx in (
            "idx_project_memberships_tenant_id_project_id",
            "project_memberships_pkey",
        )
    )

    if pg_info.major_version == 18:
        readme_md, schema_svg = render_scenario_readme(
            title="Ternary Link Tables, Leftmost-Prefix FK Dedup & Chained `USING` Joins",
            overview=(
                "Models a multi-tenant ternary membership table (`Member x Project x Role`) with "
                "4-column composite PK, automatic leftmost-prefix FK index deduplication, and "
                "strict chained `INNER JOIN ... USING (...)` across all four tables."
            ),
            tables=[Member, Project, Role, ProjectMembership],
            records=[
                SpecRecord(
                    "project_roster (4-table USING)", plan_roster.sql, 1, plan_roster.summary()
                ),
            ],
            test_file="test_links.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )
