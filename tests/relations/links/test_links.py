from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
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
        pg.select(pgm.PgIndexes)
        .columns(pgm.PgIndexes.indexname)
        .where(
            (pgm.PgIndexes.schemaname == pg_db.schema)
            & (pgm.PgIndexes.tablename == "project_membership")
        )
        .order_by(pgm.PgIndexes.indexname.asc())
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


async def test_typed_projections_xmin_optimistic_locking_and_binary_nested_records(
    pg_db: TestDB,
) -> None:
    from datetime import UTC, datetime
    from decimal import Decimal
    from uuid import UUID

    class NrAuthor(pg.Table, optimistic_lock=True):
        nr_author_id: pg.Col[int] = pg.pk(default=pg.identity())
        name: pg.Col[str] = pg.col()
        bio: pg.Col[str | None] = pg.col(default=None)

    class NrBook(
        pg.Table,
        optimistic_lock=True,
        default_filter=lambda t: t.archived.is_false(),
    ):
        nr_book_id: pg.Col[int] = pg.pk(default=pg.identity())
        nr_author_id: pg.Col[int] = pg.fk(NrAuthor.nr_author_id)
        title: pg.Col[str] = pg.col()
        price: pg.Col[Decimal] = pg.col()
        checksum: pg.Col[bytes] = pg.col()
        published_at: pg.Col[datetime] = pg.col()
        isbn: pg.Col[UUID] = pg.col()
        archived: pg.Col[bool] = pg.col(default=False)

    Author = NrAuthor
    Book = NrBook

    await pg_db.create_all(Author, Book)

    # E9: INSERT RETURNING hydrates PostgreSQL system `xmin`
    ada = await pg_db.one(
        pg.insert(Author).values(Author(name="Ada", bio="Pioneer")).returning(Author)
    )
    grace = await pg_db.one(
        pg.insert(Author).values(Author(name="Grace", bio="Compiler")).returning(Author)
    )
    assert isinstance(ada.xmin, int) and ada.xmin > 0

    # E8: ty statically infers exact tuple element types for .columns(...) and .returning(...)
    proj_2: list[tuple[int, str]] = await pg_db.all(
        pg.select(Author).columns(Author.nr_author_id, Author.name).order_by(Author.name.asc())
    )
    assert proj_2 == [(ada.nr_author_id, "Ada"), (grace.nr_author_id, "Grace")]

    ret_2: tuple[int, str] = await pg_db.one(
        pg.update(Author)
        .set(bio="Mathematician")
        .where(Author.nr_author_id == ada.nr_author_id)
        .returning(Author.nr_author_id, Author.name)
    )
    assert ret_2 == (ada.nr_author_id, "Ada")

    # E9: Stale `ada.xmin` after the concurrent UPDATE above MUST raise OptimisticLockError!
    with pytest.raises(pg.OptimisticLockError, match="Concurrent modification"):
        await pg_db.update_versioned(ada, pg.Patch(Author, bio="Stale write"))

    # Freshly loaded `ada_fresh` has updated `xmin`; update_versioned succeeds in 1 RTT!
    ada_fresh = await pg_db.one(pg.select(Author).where(Author.nr_author_id == ada.nr_author_id))
    assert ada_fresh.xmin is not None and ada_fresh.xmin != ada.xmin
    async with pg_db.trace() as tr_ver:
        ada_v2 = await pg_db.update_versioned(ada_fresh, pg.Patch(Author, bio="Analyst"))
    assert tr_ver.rtts == 1
    assert ada_v2.bio == "Analyst" and ada_v2.xmin is not None and ada_v2.xmin != ada_fresh.xmin

    # E9 guardrails: unsaved instance (xmin=None) and non-locked table
    with pytest.raises(pg.OptimisticLockError, match="without a hydrated xmin"):
        await pg_db.update_versioned(Author(name="Unsaved"), pg.Patch(Author, bio="x"))

    class NrPlain(pg.Table):
        nr_plain_id: pg.Col[int] = pg.pk(default=pg.identity())
        val: pg.Col[str] = pg.col()

    PlainRow = NrPlain

    with pytest.raises(pg.SchemaLintError, match="optimistic_lock=True"):
        await pg_db.update_versioned(PlainRow(nr_plain_id=1, val="a"), pg.Patch(PlainRow, val="b"))

    # E10: 1-RTT binary RECORD[] nested load (bytea, >28-digit Decimal, UUID, timestamptz)
    big_price = Decimal("123456789012345678901234567890.12345")
    ts = datetime(2026, 5, 1, 9, 30, 0, tzinfo=UTC)
    isbn1 = UUID("11111111-1111-7111-8111-111111111111")
    isbn2 = UUID("22222222-2222-7222-8222-222222222222")
    raw_sig = b"\x00\xde\xad\xbe\xef\xff"
    await pg_db.execute(
        pg.insert_many(
            Book,
            [
                Book(
                    nr_author_id=ada.nr_author_id,
                    title="Notes on the Engine",
                    price=big_price,
                    checksum=raw_sig,
                    published_at=ts,
                    isbn=isbn1,
                ),
                Book(
                    nr_author_id=ada.nr_author_id,
                    title="Archived Draft",
                    price=Decimal("0.01"),
                    checksum=b"\x01",
                    published_at=ts,
                    isbn=isbn2,
                    archived=True,
                ),
            ],
        )
    )

    q_nested = (
        pg.nested_records(
            Author,
            Book,
            on=(Author.nr_author_id, Book.nr_author_id),
            child_order_by=(Book.title.asc(),),
        )
        .order_by(Author.name.asc())
        .tag("relations.nested_records")
    )
    async with pg_db.trace() as tr_nr:
        loaded: list[tuple[NrAuthor, list[NrBook]]] = await pg_db.all(q_nested)
    assert tr_nr.rtts == 1
    assert len(loaded) == 2
    loaded_ada, ada_books = loaded[0]
    loaded_grace, grace_books = loaded[1]
    assert loaded_ada.name == "Ada" and loaded_ada.xmin == ada_v2.xmin
    assert loaded_grace.name == "Grace" and grace_books == []
    assert len(ada_books) == 1
    b0 = ada_books[0]
    assert isinstance(b0, Book)
    assert b0.title == "Notes on the Engine"
    assert b0.price == big_price
    assert b0.checksum == raw_sig
    assert b0.published_at == ts
    assert b0.isbn == isbn1
    assert isinstance(b0.xmin, int) and b0.xmin > 0

    # .where(...), .limit(...), .unfiltered(reason=...) on NestedRecords
    unfiltered_loaded = await pg_db.all(
        q_nested.where(Author.nr_author_id == ada.nr_author_id)
        .limit(1)
        .unfiltered(reason="include archived books")
    )
    assert len(unfiltered_loaded) == 1
    assert [b.title for b in unfiltered_loaded[0][1]] == ["Archived Draft", "Notes on the Engine"]

    with pytest.raises(ValueError, match="non-empty reason"):
        q_nested.unfiltered(reason=" ")

    assert (
        "ARRAY("
        in pg.compile(
            pg.nested_records(PlainRow, PlainRow, on=(PlainRow.nr_plain_id, PlainRow.nr_plain_id))
        ).sql
    )
