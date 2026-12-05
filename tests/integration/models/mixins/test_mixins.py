from datetime import datetime
from typing import Any, assert_type

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.models.mixins.schema import Article, TenantScoped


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
    assert any(name.startswith("pk_") for name in plan.index_names)


def test_nested_abstract_mixins_repr_and_slot_assignment() -> None:
    class BaseAudit(pg.Table, abstract=True):
        created_by: pg.Col[str] = pg.col()

    class ExtendedAudit(BaseAudit, abstract=True):
        updated_by: pg.Col[str | None] = pg.col(default=None)

    class Note(ExtendedAudit, schema="public"):
        note_id: pg.Col[int] = pg.pk(default=pg.identity())
        body: pg.Col[str] = pg.col()

    n = Note(created_by="ada", body="hello")
    assert n.updated_by is None
    n.updated_by = "grace"
    assert n.updated_by == "grace"
    assert "Note(" in repr(n)
    assert "created_by='ada'" in repr(n)
    alias_n = Note.alias("n1")
    assert alias_n.__name__ == "Note(n1)"
    assert "body" in alias_n.__pg_columns__


async def test_declarative_relation_filters_and_unfiltered_escape_hatch(pg_db: TestDB) -> None:
    from datetime import UTC, datetime

    import pytest

    class SoftDeletable(pg.Table, abstract=True):
        deleted_at: pg.Col[datetime | None] = pg.col(default=None)

        @classmethod
        def __default_filter__(cls) -> pg.Expr[bool]:
            return cls.deleted_at.is_null()

    class RfWorkspace(SoftDeletable, schema="public"):
        rf_workspace_id: pg.Col[int] = pg.pk(default=pg.identity())
        name: pg.Col[str] = pg.col(unique=True)

    class RfDoc(SoftDeletable, schema="public"):
        rf_doc_id: pg.Col[int] = pg.pk(default=pg.identity())
        rf_workspace_id: pg.Col[int] = pg.fk(
            RfWorkspace.rf_workspace_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )
        title: pg.Col[str] = pg.col()

    Workspace = RfWorkspace
    Doc = RfDoc

    await pg_db.create_all(Workspace, Doc)
    now_ts = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    w_live = await pg_db.one(
        pg.insert(Workspace).values(Workspace(name="live")).returning(Workspace)
    )
    w_del = await pg_db.one(
        pg.insert(Workspace)
        .values(Workspace(name="deleted", deleted_at=now_ts))
        .returning(Workspace)
    )
    d_live = await pg_db.one(
        pg.insert(Doc)
        .values(Doc(rf_workspace_id=w_live.rf_workspace_id, title="visible"))
        .returning(Doc)
    )
    d_del = await pg_db.one(
        pg.insert(Doc)
        .values(Doc(rf_workspace_id=w_live.rf_workspace_id, title="hidden", deleted_at=now_ts))
        .returning(Doc)
    )

    # SELECT filters soft-deleted rows by default; .unfiltered(reason=...) exposes them
    assert [w.name for w in await pg_db.all(pg.select(Workspace))] == ["live"]
    all_ws = await pg_db.all(
        pg.select(Workspace).unfiltered(reason="audit").order_by(Workspace.name.asc())
    )
    assert [w.name for w in all_ws] == ["deleted", "live"]

    # LEFT JOIN onto filtered child only joins live children unless unfiltered
    joined = await pg_db.all(
        pg.select(Workspace)
        .join(Doc, kind=pg.enums.JoinKind.LEFT)
        .columns(Workspace.name, Doc.title)
        .order_by(Workspace.name.asc(), Doc.title.asc())
    )
    assert joined == [("live", "visible")]
    joined_all = await pg_db.all(
        pg.select(Workspace)
        .join(Doc, kind=pg.enums.JoinKind.LEFT)
        .columns(Workspace.name, Doc.title)
        .unfiltered(reason="audit join")
        .order_by(Workspace.name.asc(), Doc.title.asc())
    )
    assert joined_all == [("deleted", None), ("live", "hidden"), ("live", "visible")]

    # UPDATE and DELETE ignore soft-deleted rows by default; .unfiltered(reason=...) reaches them
    upd_default = await pg_db.execute(
        pg.update(Doc).set(title="touched").where(Doc.rf_doc_id == d_del.rf_doc_id)
    )
    assert upd_default == 0
    upd_unfiltered = await pg_db.execute(
        pg.update(Doc)
        .set(title="restored-title")
        .where(Doc.rf_doc_id == d_del.rf_doc_id)
        .unfiltered(reason="admin restore")
    )
    assert upd_unfiltered == 1

    # lateral_jsonb filters both parent and child; .unfiltered(reason=...) bypasses both
    lat = await pg_db.all(
        pg.lateral_jsonb(
            Workspace,
            Doc,
            on=(Workspace.rf_workspace_id, Doc.rf_workspace_id),
            fields=[Doc.title],
            alias="docs",
            parent_cols=[Workspace.name],
        )
    )
    assert lat == [("live", [{"title": "visible"}])]
    lat_all = await pg_db.all(
        pg.lateral_jsonb(
            Workspace,
            Doc,
            on=(Workspace.rf_workspace_id, Doc.rf_workspace_id),
            fields=[Doc.title],
            alias="docs",
            parent_cols=[Workspace.name],
        )
        .unfiltered(reason="audit lateral")
        .order_by(Workspace.name.asc())
    )
    assert len(lat_all) == 2
    docs = lat_all[1][1]
    assert isinstance(docs, list)
    assert len(docs) == 2

    # split_load respects child default_filter and SplitRelation.unfiltered_reason
    docs_rel = pg.SplitRelation(
        name="docs",
        child_table=Doc,
        child_fk=Doc.rf_workspace_id,
        parent_key=Workspace.rf_workspace_id,
    )
    split_filtered = await pg_db.split_load(pg.select(Workspace), relations=[docs_rel])
    assert [d.title for d in split_filtered.for_parent(docs_rel, w_live.rf_workspace_id)] == [
        "visible"
    ]

    docs_unfiltered_rel = pg.SplitRelation(
        name="docs",
        child_table=Doc,
        child_fk=Doc.rf_workspace_id,
        parent_key=Workspace.rf_workspace_id,
        unfiltered_reason="audit split",
        order_by=(Doc.title.asc(),),
    )
    split_unfiltered = await pg_db.split_load(pg.select(Workspace), relations=[docs_unfiltered_rel])
    assert [
        d.title for d in split_unfiltered.for_parent(docs_unfiltered_rel, w_live.rf_workspace_id)
    ] == [
        "restored-title",
        "visible",
    ]

    # MERGE scopes target matches by target default_filter
    class RfWsPatch(pg.Table, temp=True):
        name: pg.Col[str] = pg.col()

    WsPatch = RfWsPatch

    merged_count = await pg_db.execute(
        pg.merge(Workspace)
        .using_rows([WsPatch(name=w_del.name)])
        .on((Workspace.name, WsPatch.name))
        .when_matched_update(name=WsPatch.name)
    )
    assert merged_count == 0

    # DELETE respects default_filter unless .unfiltered(reason=...)
    assert await pg_db.execute(pg.delete(Doc).where(Doc.rf_doc_id == d_del.rf_doc_id)) == 0
    assert (
        await pg_db.execute(
            pg.delete(Doc).where(Doc.rf_doc_id == d_del.rf_doc_id).unfiltered(reason="purge")
        )
        == 1
    )
    assert await pg_db.execute(pg.delete(Doc).where(Doc.rf_doc_id == d_live.rf_doc_id)) == 1

    # Guardrails
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.select(Workspace).unfiltered(reason="  ")
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.lateral_jsonb(
            Workspace,
            Doc,
            on=(Workspace.rf_workspace_id, Doc.rf_workspace_id),
            fields=[Doc.title],
            alias="docs",
        ).unfiltered(reason="")
    with pytest.raises(pg.SchemaLintError, match="must be a"):
        type(
            "BadFilterNotCallable",
            (pg.Table,),
            {
                "__annotations__": {"bad_filter_not_callable_id": pg.Col[int]},
                "bad_filter_not_callable_id": pg.pk(default=pg.identity()),
                "__default_filter__": ["nope"],
            },
        )

    with pytest.raises(pg.SchemaLintError, match=r"pg\.Expr"):

        class BadFilterReturn(pg.Table, schema="public"):
            bad_filter_return_id: pg.Col[int] = pg.pk(default=pg.identity())

            @classmethod
            def __default_filter__(cls) -> Any:
                return "not-expr"
