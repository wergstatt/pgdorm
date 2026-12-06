from datetime import datetime
from decimal import Decimal
from typing import Any, assert_type

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    GuestReview,
    SecurityAlert,
    SecurityDeskLog,
)
from tests.test_support.factories import create_dorm_schema, seed_lisbon


async def test_abstract_mixins_jsonb_and_virtual_projection(
    pg_db: TestDB,
    pg_snapshot: Any,
) -> None:
    # Attempting to DDL-create an abstract mixin fails fast!
    with pytest.raises(TypeError, match="abstract mixin"):
        await pg_db.create_all(SecurityDeskLog)

    await create_dorm_schema(pg_db)
    dorm, _rooms, guests = await seed_lisbon(pg_db)

    alert = await pg_db.one(
        pg.insert(SecurityAlert)
        .values(
            SecurityAlert(
                wing="EAST",
                dormitory_id=dorm.dormitory_id,
                message="Trunk scanner calibrated",
                logged_by="ada",
                shift_code="NIGHT",
            )
        )
        .returning(SecurityAlert)
        .tag("mixins.insert_security_alert")
    )
    assert_type(SecurityAlert.logged_by, pg.Col[str])
    assert_type(SecurityAlert.shift_code, pg.Col[str])
    assert_type(alert, SecurityAlert)
    assert_type(alert.logged_by, str)
    assert_type(alert.shift_code, str)
    assert alert.logged_by == "ada"
    assert alert.shift_code == "NIGHT"
    assert not hasattr(alert, "__dict__")

    # Mixin columns work in typed WHERE and ORDER BY expressions
    by_shift = await pg_db.all(
        pg.select(SecurityAlert)
        .where((SecurityAlert.logged_by == "ada") & (SecurityAlert.shift_code == "NIGHT"))
        .order_by(SecurityAlert.security_alert_id.desc())
        .tag("mixins.alerts_by_shift")
    )
    assert by_shift == [alert]

    # PG 18 VIRTUAL generated column (`Guest.full_name`) + JSONB `@>` contains (`GuestReview.meta`)
    review = await pg_db.one(
        pg.insert(GuestReview)
        .values(
            GuestReview(
                guest_id=guests[0].guest_id,
                title="PG 18 JSONB & Virtual Columns",
                body="Spacious reinforced floor",
                score=Decimal("9.5"),
                meta={"region": "eu-central", "tags": ["pg18", "rust"], "views": 100},
            )
        )
        .returning(GuestReview)
        .tag("mixins.insert_review")
    )
    assert_type(GuestReview.created_at, pg.Col[datetime])
    assert_type(review.created_at, datetime)
    assert isinstance(review.created_at, datetime)
    assert guests[0].full_name == "Jumbo Kalahari"
    assert review.meta == {"region": "eu-central", "tags": ["pg18", "rust"], "views": 100}
    assert review == pg_snapshot(name="article_with_jsonb_and_mixins")

    by_meta = await pg_db.all(
        pg.select(GuestReview)
        .where(
            (GuestReview.guest_id == guests[0].guest_id)
            & GuestReview.meta.contains({"region": "eu-central"})
        )
        .order_by(GuestReview.created_at.desc())
        .tag("mixins.reviews_by_meta")
    )
    assert by_meta == [review]
    assert not hasattr(review, "__dict__")

    q_by_id = (
        pg.select(GuestReview)
        .where(GuestReview.guest_review_id == review.guest_review_id)
        .tag("mixins.get_review")
    )
    plan = await pg_db.explain(q_by_id, disable_seqscan=True)
    plan.assert_no_seq_scan()
    assert any(name.startswith("pk_") for name in plan.index_names)


def test_nested_abstract_mixins_repr_and_slot_assignment() -> None:
    # SecurityAlert inherits through nested abstract mixins: SecurityTable -> SecurityDeskLog
    alert = SecurityAlert(
        wing="WEST",
        dormitory_id=1,
        message="hello",
        logged_by="ada",
        shift_code="DAY",
    )
    assert alert.logged_by == "ada"
    alert.logged_by = "grace"
    assert alert.logged_by == "grace"
    assert "SecurityAlert(" in repr(alert)
    assert "logged_by='grace'" in repr(alert)
    alias_a = SecurityAlert.alias("sa1")
    assert alias_a.__name__ == "SecurityAlert(sa1)"
    assert "message" in alias_a.__pg_columns__
    assert "logged_by" in alias_a.__pg_columns__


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
