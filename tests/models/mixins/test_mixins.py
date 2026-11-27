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
    assert not hasattr(created, "__dict__")
    assert created.tenant_id == 42
    assert created.region == "eu-central"
    assert created.meta == {"region": "eu-central", "tags": ["pg18", "rust"], "views": 100}
    assert created == pg_snapshot(name="article_with_jsonb_and_mixins")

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
            records=[SpecRecord("get_article", plan.sql, 1, plan.summary())],
            test_file="test_mixins.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )
