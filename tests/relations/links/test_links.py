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
    # Own PK `project_membership_id` + `UNIQUE (tenant_id, member_id, project_id, role_id)`
    # covers `(tenant_id, member_id)` so NO redundant index is created, while
    # `(tenant_id, project_id)` and `(tenant_id, role_id)` ARE auto-indexed!
    idx_rows = await pg_db.all(
        pg.select(pg.PgIndexes)
        .columns(pg.PgIndexes.indexname)
        .where(
            (pg.PgIndexes.schemaname == pg_db.schema)
            & (pg.PgIndexes.tablename == "project_membership")
        )
        .order_by(pg.PgIndexes.indexname.asc())
    )
    idx_names = [r[0] for r in idx_rows]
    assert idx_names == [
        "idx_project_membership_tenant_id_project_id",
        "idx_project_membership_tenant_id_role_id",
        "project_membership_pkey",
        "project_membership_tenant_id_member_id_project_id_role_id_key",
    ]

    members = await pg_db.all(
        pg.insert_many(
            Member,
            [
                Member(tenant_id=1, email="alice@acme.io"),
                Member(tenant_id=1, email="bob@acme.io"),
            ],
        ).returning(Member)
    )
    proj = await pg_db.one(
        pg.insert(Project).values(Project(tenant_id=1, slug="core")).returning(Project)
    )
    roles = await pg_db.all(
        pg.insert_many(
            Role,
            [
                Role(tenant_id=1, name="owner"),
                Role(tenant_id=1, name="reviewer"),
            ],
        ).returning(Role)
    )
    await pg_db.all(
        pg.insert_many(
            ProjectMembership,
            [
                ProjectMembership(
                    tenant_id=1,
                    member_id=members[0].member_id,
                    project_id=proj.project_id,
                    role_id=roles[0].role_id,
                ),
                ProjectMembership(
                    tenant_id=1,
                    member_id=members[1].member_id,
                    project_id=proj.project_id,
                    role_id=roles[1].role_id,
                ),
            ],
        ).returning(ProjectMembership)
    )

    # Chained 4-table composite `JOIN ... USING (...)` with strict `require_using=True`!
    q_roster = (
        pg.select(ProjectMembership)
        .join(Member, require_using=True)
        .join(Project, require_using=True)
        .join(Role, require_using=True)
        .columns(Project.slug, Member.email, Role.name)
        .where(
            (ProjectMembership.tenant_id == 1) & (ProjectMembership.project_id == proj.project_id)
        )
        .order_by(Member.member_id.asc())
        .tag("links.project_roster")
    )
    roster = await pg_db.all(q_roster)
    assert roster == pg_snapshot(name="ternary_project_roster")

    plan_roster = await pg_db.explain(q_roster, disable_seqscan=True)
    plan_roster.assert_no_seq_scan()
    # Every table in the 4-way USING join uses an index (zero Seq Scans!)
    plan_roster.assert_uses_index("member_tenant_id_member_id_key")
    plan_roster.assert_uses_index("project_tenant_id_project_id_key")
    plan_roster.assert_uses_index("role_tenant_id_role_id_key")

    # Querying by the non-prefix composite FK `(tenant_id, project_id)` directly:
    q_by_project = (
        pg.select(ProjectMembership)
        .where(
            (ProjectMembership.tenant_id == 1) & (ProjectMembership.project_id == proj.project_id)
        )
        .tag("links.memberships_by_project")
    )
    plan_by_project = await pg_db.explain(q_by_project, disable_seqscan=True)
    plan_by_project.assert_no_seq_scan()
    plan_by_project.assert_uses_index("idx_project_membership_tenant_id_project_id")

    if pg_info.major_version == 18:
        assert plan_roster == pg_snapshot(name="plan_project_roster")
        assert plan_by_project == pg_snapshot(name="plan_memberships_by_project")
        readme_md, schema_svg = render_scenario_readme(
            title="Ternary Link Tables, Leftmost-Prefix FK Dedup & Chained `USING` Joins",
            overview=(
                "Models a multi-tenant ternary membership table (`Member x Project x Role`) with "
                "its own `project_membership_id` PK, a 4-column `UNIQUE` constraint deduplicating "
                "the leading FK index, and strict chained `INNER JOIN ... USING (...)`."
            ),
            tables=[Member, Project, Role, ProjectMembership],
            records=[
                SpecRecord(
                    test_name="project_roster (4-table USING)",
                    sql=plan_roster.sql,
                    rtts=1,
                    plan_summary=plan_roster.summary(),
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
