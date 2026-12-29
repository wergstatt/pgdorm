from datetime import datetime
from decimal import Decimal
from typing import Any, assert_type

import pytest

import pgdorm as pgd
from pgdorm.model import BoundCol
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    GuestReview,
    SecurityAlert,
    SecurityDeskLog,
    Species,
    StageGuestFeed,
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
        pgd.insert(SecurityAlert)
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
    assert_type(SecurityAlert.logged_by, BoundCol[SecurityAlert, str])
    assert_type(SecurityAlert.shift_code, BoundCol[SecurityAlert, str])
    assert_type(alert, SecurityAlert)
    assert_type(alert.logged_by, str)
    assert_type(alert.shift_code, str)
    assert alert.logged_by == "ada"
    assert alert.shift_code == "NIGHT"
    assert not hasattr(alert, "__dict__")

    # Mixin columns work in typed WHERE and ORDER BY expressions
    by_shift = await pg_db.all(
        pgd.select(SecurityAlert)
        .where((SecurityAlert.logged_by == "ada") & (SecurityAlert.shift_code == "NIGHT"))
        .order_by(SecurityAlert.security_alert_id.desc())
        .tag("mixins.alerts_by_shift")
    )
    assert by_shift == [alert]

    # PG 18 VIRTUAL generated column (`Guest.full_name`) + `GuestReview` mixin columns
    review = await pg_db.one(
        pgd.insert(GuestReview)
        .values(
            GuestReview(
                guest_id=guests[0].guest_id,
                title="PG 18 Virtual Columns & Mixins",
                body="Spacious reinforced floor",
                score=Decimal("9.5"),
            )
        )
        .returning(GuestReview)
        .tag("mixins.insert_review")
    )
    assert_type(GuestReview.created_at, BoundCol[GuestReview, datetime])
    assert_type(review.created_at, datetime)
    assert isinstance(review.created_at, datetime)
    assert guests[0].full_name == "Jumbo Kalahari"
    assert review == pg_snapshot(name="article_with_jsonb_and_mixins")

    by_score = await pg_db.all(
        pgd.select(GuestReview)
        .where((GuestReview.guest_id == guests[0].guest_id) & (GuestReview.score >= Decimal("9.0")))
        .order_by(GuestReview.created_at.desc())
        .tag("mixins.reviews_by_score")
    )
    assert by_score == [review]
    assert not hasattr(review, "__dict__")

    q_by_id = (
        pgd.select(GuestReview)
        .where(GuestReview.guest_review_id == review.guest_review_id)
        .tag("mixins.get_review")
    )
    plan = await pg_db.explain(q_by_id, pgd.ExplainOptions(disable_seqscan=True))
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

    class SoftDeletable(pgd.Table, abstract=True):
        deleted_at: pgd.Col[datetime | None] = pgd.col(default=None)

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool]:
            return cls.deleted_at.is_null()

    class RfWorkspace(SoftDeletable, schema="public"):
        rf_workspace_id: pgd.Col[int] = pgd.pk()
        name: pgd.Col[str] = pgd.col(unique=True)

    class RfDoc(SoftDeletable, schema="public"):
        rf_doc_id: pgd.Col[int] = pgd.pk()
        rf_workspace_id: pgd.Col[int] = pgd.fk(
            RfWorkspace.rf_workspace_id, on_delete=pgd.enums.OnDelete.NO_ACTION
        )
        title: pgd.Col[str] = pgd.col()

    Workspace = RfWorkspace
    Doc = RfDoc

    await pg_db.create_all(Workspace, Doc)
    now_ts = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    w_live = await pg_db.one(
        pgd.insert(Workspace).values(Workspace(name="live")).returning(Workspace)
    )
    w_del = await pg_db.one(
        pgd.insert(Workspace)
        .values(Workspace(name="deleted", deleted_at=now_ts))
        .returning(Workspace)
    )
    d_live = await pg_db.one(
        pgd.insert(Doc)
        .values(Doc(rf_workspace_id=w_live.rf_workspace_id, title="visible"))
        .returning(Doc)
    )
    d_del = await pg_db.one(
        pgd.insert(Doc)
        .values(Doc(rf_workspace_id=w_live.rf_workspace_id, title="hidden", deleted_at=now_ts))
        .returning(Doc)
    )

    # SELECT filters soft-deleted rows by default; .unfiltered(reason=...) exposes them
    assert [w.name for w in await pg_db.all(pgd.select(Workspace))] == ["live"]
    all_ws = await pg_db.all(
        pgd.select(Workspace).unfiltered(reason="audit").order_by(Workspace.name.asc())
    )
    assert [w.name for w in all_ws] == ["deleted", "live"]

    # LEFT JOIN onto filtered child only joins live children unless unfiltered
    joined = await pg_db.all(
        pgd.select(Workspace)
        .join(Doc, kind=pgd.enums.JoinKind.LEFT)
        .columns(Workspace.name, Doc.title)
        .order_by(Workspace.name.asc(), Doc.title.asc())
    )
    assert joined == [("live", "visible")]
    joined_all = await pg_db.all(
        pgd.select(Workspace)
        .join(Doc, kind=pgd.enums.JoinKind.LEFT)
        .columns(Workspace.name, Doc.title)
        .unfiltered(reason="audit join")
        .order_by(Workspace.name.asc(), Doc.title.asc())
    )
    assert joined_all == [("deleted", None), ("live", "hidden"), ("live", "visible")]

    # UPDATE and DELETE ignore soft-deleted rows by default; .unfiltered(reason=...) reaches them
    upd_default = await pg_db.execute(
        pgd.update(Doc).set(title="touched").where(Doc.rf_doc_id == d_del.rf_doc_id)
    )
    assert upd_default == 0
    upd_unfiltered = await pg_db.execute(
        pgd.update(Doc)
        .set(title="restored-title")
        .where(Doc.rf_doc_id == d_del.rf_doc_id)
        .unfiltered(reason="admin restore")
    )
    assert upd_unfiltered == 1

    # Select.include respects child default_filter and .unfiltered(reason=...)
    from pydantic import BaseModel

    class WorkspaceWithDocs(BaseModel):
        rf_workspace_id: int
        name: str
        docs: list[Doc]

    nested_filtered = await pg_db.all(
        pgd.select(Workspace)
        .include(pgd.include(Doc, alias="docs", order_by=Doc.title.asc()))
        .into(WorkspaceWithDocs)
    )
    assert [w.name for w in nested_filtered] == ["live"]
    assert [d.title for d in nested_filtered[0].docs] == ["visible"]

    nested_unfiltered = await pg_db.all(
        pgd.select(Workspace)
        .include(pgd.include(Doc, alias="docs", order_by=Doc.title.asc()))
        .where(Workspace.rf_workspace_id == w_live.rf_workspace_id)
        .unfiltered(reason="audit include")
        .into(WorkspaceWithDocs)
    )
    assert [d.title for d in nested_unfiltered[0].docs] == [
        "restored-title",
        "visible",
    ]

    # MERGE scopes target matches by target default_filter
    merged_count = await pg_db.execute(
        pgd.merge(Workspace)
        .using_rows(
            [
                StageGuestFeed(
                    email="del@dorm.pt",
                    first_name=w_del.name,
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                )
            ]
        )
        .on((Workspace.name, StageGuestFeed.first_name))
        .when_matched_update(name=StageGuestFeed.first_name)
    )
    assert merged_count == 0

    # DELETE respects default_filter unless .unfiltered(reason=...)
    assert await pg_db.execute(pgd.delete(Doc).where(Doc.rf_doc_id == d_del.rf_doc_id)) == 0
    assert (
        await pg_db.execute(
            pgd.delete(Doc).where(Doc.rf_doc_id == d_del.rf_doc_id).unfiltered(reason="purge")
        )
        == 1
    )
    assert await pg_db.execute(pgd.delete(Doc).where(Doc.rf_doc_id == d_live.rf_doc_id)) == 1

    # Guardrails
    with pytest.raises(ValueError, match="non-empty reason"):
        pgd.select(Workspace).unfiltered(reason="  ")
    with pytest.raises(pgd.errors.SchemaLintError, match="must be a"):
        type(
            "BadFilterNotCallable",
            (pgd.Table,),
            {
                "__annotations__": {"bad_filter_not_callable_id": pgd.Col[int]},
                "bad_filter_not_callable_id": pgd.pk(),
                "__default_filter__": ["nope"],
            },
        )

    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.Expr"):

        class BadFilterReturn(pgd.Table, schema="public"):
            bad_filter_return_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __default_filter__(cls) -> Any:
                return "not-expr"


@pytest.mark.negative_guardrail
async def test_combined_abstract_mixins_both_orders_filters_constraints_and_sti_live(
    pg_db: TestDB,
) -> None:
    import pgdorm.migrate as pgdm
    from tests.integration.models.mixins.typecheck import verify_combined_abstract_mixin_types

    verify_combined_abstract_mixin_types()

    class AuditedMixin(pgd.Table, abstract=True):
        created_at: pgd.Col[datetime] = pgd.created_at()
        actor: pgd.Col[str] = pgd.col(default="clerk")

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(cls.created_at),
                pgd.Check(cls.actor != ""),
            )

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool]:
            return cls.actor != "archived_bot"

    class SoftDeleteMixin(pgd.Table, abstract=True):
        deleted: pgd.Col[bool] = pgd.col(default=False)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Index(cls.deleted),)

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool]:
            return cls.deleted.is_false()

    class NoteForward(AuditedMixin, SoftDeleteMixin, schema=pg_db.schema):
        note_forward_id: pgd.Col[int] = pgd.pk()
        slug: pgd.Col[str] = pgd.col()

    class NoteReverse(SoftDeleteMixin, AuditedMixin, schema=pg_db.schema):
        note_reverse_id: pgd.Col[int] = pgd.pk()
        slug: pgd.Col[str] = pgd.col()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (*super().__constraints__(), pgd.Unique(cls.slug))

    class OutboxKindType(pgd.TypeTable, schema=pg_db.schema):
        EMAIL = 1
        SMS = 2

    class OutboxEntry(AuditedMixin, SoftDeleteMixin, schema=pg_db.schema):
        outbox_entry_id: pgd.Col[int] = pgd.pk()
        outbox_kind_type_id: pgd.Col[OutboxKindType] = pgd.discriminator(OutboxKindType)
        recipient: pgd.Col[str] = pgd.col()

    class SmsCarrierMixin(pgd.Table, abstract=True):
        carrier_code: pgd.Col[str] = pgd.col()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Check(cls.carrier_code != ""),)

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool]:
            return cls.carrier_code != "muted"

    class EmailEntry(OutboxEntry, variant=OutboxKindType.EMAIL):
        subject: pgd.Col[str] = pgd.col()

    class SmsEntry(SmsCarrierMixin, OutboxEntry, variant=OutboxKindType.SMS):
        phone_number: pgd.Col[str] = pgd.col()

    tables = (NoteForward, NoteReverse, OutboxKindType, OutboxEntry, EmailEntry, SmsEntry)
    await pg_db.create_all(*tables)
    plan = await pgdm.plan_migration(pg_db, tables, schema=pg_db.schema)
    assert plan.ops == ()

    # Both NoteForward (Audited, SoftDelete) and NoteReverse (SoftDelete, Audited) filter BOTH
    # predicates simultaneously via AND, and hydrate zero-__dict__ rows.
    await pg_db.execute(
        pgd.insert(NoteForward).values(
            [
                NoteForward(slug="visible", actor="ada", deleted=False),
                NoteForward(slug="soft-del", actor="ada", deleted=True),
                NoteForward(slug="bot-only", actor="archived_bot", deleted=False),
                NoteForward(slug="bot-and-del", actor="archived_bot", deleted=True),
            ]
        )
    )
    await pg_db.execute(
        pgd.insert(NoteReverse).values(
            [
                NoteReverse(slug="rev-visible", actor="grace", deleted=False),
                NoteReverse(slug="rev-soft-del", actor="grace", deleted=True),
                NoteReverse(slug="rev-bot-only", actor="archived_bot", deleted=False),
            ]
        )
    )

    fwd_rows = await pg_db.all(pgd.select(NoteForward).order_by(NoteForward.slug.asc()))
    assert [r.slug for r in fwd_rows] == ["visible"]
    assert not hasattr(fwd_rows[0], "__dict__")

    fwd_all = await pg_db.all(
        pgd.select(NoteForward).unfiltered(reason="audit all").order_by(NoteForward.slug.asc())
    )
    assert len(fwd_all) == 4

    rev_rows = await pg_db.all(pgd.select(NoteReverse).order_by(NoteReverse.slug.asc()))
    assert [r.slug for r in rev_rows] == ["rev-visible"]
    assert not hasattr(rev_rows[0], "__dict__")

    # Inherited Check(actor != '') from AuditedMixin and Unique(slug) on NoteReverse both enforce
    with pytest.raises(pgd.errors.CheckViolationError):
        await pg_db.execute(pgd.insert(NoteForward).values(NoteForward(slug="bad-actor", actor="")))

    with pytest.raises(pgd.errors.UniqueViolationError):
        await pg_db.execute(
            pgd.insert(NoteReverse).values(NoteReverse(slug="rev-visible", actor="linus"))
        )

    # STI root + variant combined with abstract mixins: polymorphic + variant queries & checks
    await pg_db.execute(
        pgd.insert(EmailEntry).values(
            [
                EmailEntry(recipient="a@dorm.test", subject="Welcome", actor="ada", deleted=False),
                EmailEntry(recipient="b@dorm.test", subject="Deleted", actor="ada", deleted=True),
            ]
        )
    )
    await pg_db.execute(
        pgd.insert(SmsEntry).values(
            [
                SmsEntry(
                    recipient="ada",
                    carrier_code="telco1",
                    phone_number="+351111",
                    actor="ada",
                    deleted=False,
                ),
                SmsEntry(
                    recipient="muted-user",
                    carrier_code="muted",
                    phone_number="+351222",
                    actor="ada",
                    deleted=False,
                ),
                SmsEntry(
                    recipient="bot-sms",
                    carrier_code="telco1",
                    phone_number="+351333",
                    actor="archived_bot",
                    deleted=False,
                ),
            ]
        )
    )

    # Root query applies AuditedMixin & SoftDeleteMixin filters (excludes deleted Email + bot Sms)
    root_entries = await pg_db.all(
        pgd.select(OutboxEntry).order_by(OutboxEntry.outbox_entry_id.asc())
    )
    assert [r.recipient for r in root_entries] == ["a@dorm.test", "ada", "muted-user"]
    assert isinstance(root_entries[0], EmailEntry)
    assert isinstance(root_entries[1], SmsEntry)
    assert not hasattr(root_entries[1], "__dict__")

    # Variant query on SmsEntry applies all three inherited default filters simultaneously
    sms_entries = await pg_db.all(pgd.select(SmsEntry).order_by(SmsEntry.outbox_entry_id.asc()))
    assert [s.recipient for s in sms_entries] == ["ada"]

    # Variant-scoped Check from SmsCarrierMixin enforces in PostgreSQL for SMS rows only
    with pytest.raises(pgd.errors.CheckViolationError):
        await pg_db.execute(
            pgd.insert(SmsEntry).values(
                SmsEntry(recipient="bad-carrier", carrier_code="", phone_number="+351999")
            )
        )
