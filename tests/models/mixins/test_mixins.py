from datetime import datetime
from pathlib import Path
from typing import Any, assert_type

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.models.mixins.schema import Article, TenantScoped


async def test_abstract_mixins_jsonb_and_virtual_projection(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    # Attempting to DDL-create an abstract mixin fails fast!
    with pytest.raises(TypeError, match="abstract mixin"):
        await pg_db.create_all(TenantScoped)

    await pg_db.create_all(Article)

    created = await pg_db.one(
        pg.insert(Article)
        .values(
            Article(
                tenant_id=42,
                title="PG 18 JSONB Virtual Columns",
                meta={"region": "eu-central", "tags": ["pg18", "rust"], "views": 100},
            )
        )
        .returning(Article)
        .tag("mixins.insert_article")
    )
    assert_type(Article.tenant_id, pg.Col[int])
    assert_type(Article.created_at, pg.Col[datetime])
    assert_type(created, Article)
    assert_type(created.tenant_id, int)
    assert_type(created.created_at, datetime)
    assert created.tenant_id == 42
    assert isinstance(created.created_at, datetime)
    assert created.region == "eu-central"
    assert created.meta == {"region": "eu-central", "tags": ["pg18", "rust"], "views": 100}
    assert created == pg_snapshot(name="article_with_jsonb_and_mixins")

    # Mixin columns work in typed WHERE, JSONB `@>` contains, and ORDER BY expressions
    by_tenant = await pg_db.all(
        pg.select(Article)
        .where((Article.tenant_id == 42) & Article.meta.contains({"region": "eu-central"}))
        .order_by(Article.created_at.desc())
        .tag("mixins.articles_by_tenant")
    )
    assert by_tenant == [created]
    assert not hasattr(created, "__dict__")

    q_by_id = (
        pg.select(Article).where(Article.article_id == created.article_id).tag("mixins.get_article")
    )
    plan = await pg_db.explain(q_by_id, disable_seqscan=True)
    plan.assert_no_seq_scan()
    plan.assert_uses_index("article_pkey")

    if pg_info.major_version == 18:
        assert plan == pg_snapshot(name="plan_get_article")
        readme_md, schema_svg = render_scenario_readme(
            title="Abstract Mixins, Typed `Jsonb[T]` & PG 18 Virtual Projections",
            overview=(
                "Combines slot-safe `abstract=True` mixins (`TenantScoped`, `Timestamped`) "
                "with binary `JSONB` (`pg.Jsonb[dict[str, Any]]`) and a zero-storage PG 18 "
                "`VIRTUAL` generated column projecting `meta->>'region'`."
            ),
            tables=[Article],
            records=[
                SpecRecord(
                    test_name="get_article",
                    sql=plan.sql,
                    rtts=1,
                    plan_summary=plan.summary(),
                )
            ],
            test_file="test_mixins.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


def test_nested_abstract_mixins_repr_and_slot_assignment() -> None:
    class BaseAudit(pg.Table, abstract=True):
        created_by: pg.Col[str] = pg.col()

    class ExtendedAudit(BaseAudit, abstract=True):
        updated_by: pg.Col[str | None] = pg.col(default=None)

    class Note(ExtendedAudit, name="note"):
        note_id: pg.Col[int] = pg.pk(default=pg.identity())
        body: pg.Col[str] = pg.col()

    n = Note(created_by="ada", body="hello")
    assert n.updated_by is None
    n.updated_by = "grace"
    assert n.updated_by == "grace"
    assert "Note(" in repr(n) and "created_by='ada'" in repr(n)
    alias_n = Note.alias("n1")
    assert alias_n.__name__ == "Note(n1)"
    assert "body" in alias_n.__pg_columns__
