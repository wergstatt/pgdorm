from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.query._internal import hydration_target
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    BookingGuest,
    BookingStatusType,
    CardPayment,
    Charge,
    CleaningTask,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    Region,
    Room,
    RoomAssignment,
    Task,
)
from tests.test_support.model_fixtures import (
    AuditTag,
    MemberProfile,
    MemberProfileNote,
    ProfilePrefs,
)


def test_nested_table_and_type_table_projections_and_guardrails() -> None:
    Lead = Guest.alias("lead")
    Companion = Guest.alias("companion")

    class _ExtraGuestSlot(NamedTuple):
        companion: Guest | None

    @dataclass(frozen=True, slots=True)
    class _PartyContainer:
        lead: Guest
        extra: _ExtraGuestSlot

    class _BookingDetail(BaseModel):
        booking: Booking
        dormitory: Dormitory
        party: _PartyContainer
        room: Room | None
        status: BookingStatusType

    q = (
        pgd.select(Booking)
        .join(Dormitory)
        .join(BookingStatusType)
        .join(Lead, via=Booking.primary_guest_id)
        .left_join(BookingGuest, via=BookingGuest.booking_id)
        .left_join(Companion, via=BookingGuest.guest_id)
        .left_join(RoomAssignment)
        .left_join(Room, via=RoomAssignment.room_id)
        .into(_BookingDetail)
    )
    sql = pgd.compile(q).sql
    assert "booking.booking_id" in sql
    assert "dormitory.code" in sql
    assert "lead.email" in sql
    assert "companion.email" in sql
    assert "room.number" in sql
    assert "booking_status_type.booking_status_type_id" in sql
    # Bridge tables joined only for traversal are omitted from SELECT.
    assert "booking_guest.booking_guest_id" not in sql
    assert "room_assignment.room_id" not in sql

    # Zero-join root Table wrapper, flat TypeTable FK scalar, generic union, and STI/CTI bindings.
    class _BookingWrapper(BaseModel):
        booking: Booking

    assert "reference_code" in pgd.compile(pgd.select(Booking).into(_BookingWrapper)).sql

    class _FlatStatusScalar(BaseModel):
        booking_id: int
        booking_status_type_id: BookingStatusType
        stay: pgd.types.Range[date] | None

    flat_status_sql = pgd.compile(pgd.select(Booking).into(_FlatStatusScalar)).sql
    assert "booking_status_type_id" in flat_status_sql
    assert "stay" in flat_status_sql

    class _UnjoinedTypeTableField(BaseModel):
        booking_id: int
        status: BookingStatusType

    with pytest.raises(pgd.errors.QueryBuildError, match="does not match any FROM/JOIN table"):
        pgd.select(Booking).into(_UnjoinedTypeTableField)

    class _StiParentHolder(BaseModel):
        booking: Booking
        payment: Payment

    sti_sql = pgd.compile(pgd.select(Booking).join(CardPayment).into(_StiParentHolder)).sql
    assert "payment.card_last4" in sti_sql
    assert "payment.iban" not in sti_sql

    class _StiSubclassByType(BaseModel):
        booking: Booking
        settled: Payment

    sti_sub_sql = pgd.compile(pgd.select(Booking).join(CardPayment).into(_StiSubclassByType)).sql
    assert "payment.card_last4" in sti_sub_sql

    class _StiNarrowHolder(BaseModel):
        booking: Booking
        card: CardPayment

    with pytest.raises(pgd.errors.QueryBuildError, match="does not match any FROM/JOIN table"):
        pgd.select(Booking).join(Payment).into(_StiNarrowHolder)

    # Ambiguous subclass match (two STI variants joined without matching field alias).
    cp = CardPayment.alias("cp")
    bt = BankTransfer.alias("bt")
    with pytest.raises(
        pgd.errors.QueryBuildError, match="ambiguously matches multiple joined tables"
    ):
        (
            pgd.select(Booking)
            .join(cp, via=cp.booking_id)
            .join(bt, via=bt.booking_id)
            .into(_StiParentHolder)
        )

    # Alias name points to wrong table type.
    class _WrongAliasType(BaseModel):
        lead: Dormitory

    with pytest.raises(pgd.errors.QueryBuildError, match="which is not a Dormitory"):
        pgd.select(Booking).join(Lead, via=Booking.primary_guest_id).into(_WrongAliasType)

    # STI subtype expansion (including aliased subtype) & exact-class Task match.
    CT = CleaningTask.alias("ct")

    class _RoomCleaning(BaseModel):
        room: Room
        cleaning: CleaningTask | None

    sti_sql = pgd.compile(pgd.select(Room).left_join(CT).into(_RoomCleaning)).sql
    assert "ct.extra_towels" in sti_sql
    assert "ct.summary" in sti_sql
    assert "ct.task_kind_type_id = $1" in sti_sql

    class _RoomBaseTask(BaseModel):
        room: Room
        parent_task: Task | None

    base_task_sql = pgd.compile(pgd.select(Room).left_join(CleaningTask).into(_RoomBaseTask)).sql
    assert "task.summary" in base_task_sql
    assert "task.extra_towels" in base_task_sql
    assert "task.requires_welder" not in base_task_sql

    # Chained INNER JOIN after LEFT JOIN propagates nullability (UsingJoin, OnJoin, & OnExprJoin),
    # while independent INNER JOIN onto a non-null table stays non-optional even when an earlier
    # outer-joined table happens to share the same USING key column (e.g. BookingGuest.booking_id).
    class _ChainedRequiredRoom(BaseModel):
        booking: Booking
        room: Room

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as Room \| None"):
        pgd.select(Booking).left_join(RoomAssignment).join(Room).into(_ChainedRequiredRoom)

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as Room \| None"):
        (
            pgd.select(Booking)
            .left_join(RoomAssignment)
            .join(Room, on=RoomAssignment.room_id == Room.room_id)
            .into(_ChainedRequiredRoom)
        )

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as Room \| None"):
        (
            pgd.select(Booking)
            .left_join(RoomAssignment)
            .join(Room, on=Room.room_id == RoomAssignment.room_id)
            .into(_ChainedRequiredRoom)
        )

    class _ChainedOptionalRoom(BaseModel):
        booking: Booking
        room: Room | None

    assert (
        "room.number"
        in pgd.compile(
            pgd.select(Booking)
            .left_join(RoomAssignment)
            .join(Room, on=RoomAssignment.room_id == Room.room_id)
            .into(_ChainedOptionalRoom)
        ).sql
    )

    class _BookingWithCharge(BaseModel):
        booking: Booking
        charge: Charge

    charge_sql = pgd.compile(
        pgd.select(Booking).left_join(BookingGuest).join(Charge).into(_BookingWithCharge)
    ).sql
    assert "charge.amount" in charge_sql

    class _ChainedRequiredCompanion(BaseModel):
        booking: Booking
        companion: Guest

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as Guest \| None"):
        (
            pgd.select(Booking)
            .left_join(BookingGuest, via=BookingGuest.booking_id)
            .join(Companion, via=BookingGuest.guest_id)
            .into(_ChainedRequiredCompanion)
        )

    class _IndependentInnerDorm(BaseModel):
        booking: Booking
        dormitory: Dormitory

    indep_sql = pgd.compile(
        pgd.select(Booking)
        .left_join(RoomAssignment)
        .join(Dormitory)
        .join(Region, on=Region.region_id == Dormitory.region_id)
        .into(_IndependentInnerDorm)
    ).sql
    assert "dormitory.dormitory_id" in indep_sql

    # Non-optional Table nested under a nullable bound DTO raises QueryBuildError.
    class _DormWithRequiredRegion(BaseModel):
        code: str
        region: Region

    class _BookingWithOptDorm(BaseModel):
        reference_code: str
        dormitory: _DormWithRequiredRegion | None

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as Region \| None"):
        (
            pgd.select(Booking)
            .left_join(Dormitory)
            .join(Region, on=Region.region_id == Dormitory.region_id)
            .into(_BookingWithOptDorm)
        )

    # Returning.into(Model) narrows RETURNING columns and supports nested Table wrappers.
    class _NoteOut(BaseModel):
        front_desk_note_id: int
        message: str

    ins_note = (
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=1, message="Desk open"))
        .returning(FrontDeskNote)
        .into(_NoteOut)
    )
    ins_note_sql = pgd.compile(ins_note).sql
    assert "RETURNING front_desk_note_id, message" in ins_note_sql
    assert "xmin" not in ins_note_sql

    class _GuestWrap(BaseModel):
        guest: Guest

    ins_wrap = (
        pgd.insert(Guest)
        .values(Guest(email="w@dorm.pt", first_name="W", last_name="Herd"))
        .returning(Guest)
        .into(_GuestWrap)
    )
    ins_wrap_sql = pgd.compile(ins_wrap).sql
    assert "RETURNING guest_id," in ins_wrap_sql
    assert "email" in ins_wrap_sql

    # Explicit column returning preserves columns unchanged.
    ins_explicit = (
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=1, message="Explicit"))
        .returning(FrontDeskNote.front_desk_note_id, FrontDeskNote.message)
        .into(_NoteOut)
    )
    assert "RETURNING front_desk_note_id, message" in pgd.compile(ins_explicit).sql


def test_typed_jsonb_columns_in_flat_and_nested_into() -> None:
    class _FlatProfileModel(BaseModel):
        member_profile_id: int
        prefs: ProfilePrefs
        opt_prefs: ProfilePrefs | None
        audit: AuditTag
        opt_audit: AuditTag | None

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _FlatProfileDc:
        member_profile_id: int
        prefs: ProfilePrefs
        opt_prefs: ProfilePrefs | None
        audit: AuditTag
        opt_audit: AuditTag | None

    from pgdorm.query._internal import FlatIntoTarget, NestedIntoTarget

    # Flat .into(...) uses flat fast path with TypeDecorator post-processors
    for dto_cls in (_FlatProfileModel, _FlatProfileDc):
        q_flat = pgd.select(MemberProfile).into(dto_cls)
        target = hydration_target(q_flat)
        assert isinstance(target, FlatIntoTarget)
        assert target.model_cls is dto_cls
        posts = dict(target.posts)
        assert set(posts) == {"member_profile_id", "prefs", "opt_prefs", "audit", "opt_audit"}
        id_post = posts["member_profile_id"]
        assert id_post is not None
        assert id_post[2] is True
        assert all(
            (p := posts[k]) is not None and p[1] is not None
            for k in ("prefs", "opt_prefs", "audit", "opt_audit")
        )

    # Nested .include(...).into(...) keeps jsonb columns as scalar leaves (not child tables)
    class _ProfileWithNotesModel(BaseModel):
        member_profile_id: int
        prefs: ProfilePrefs
        opt_prefs: ProfilePrefs | None
        audit: AuditTag
        opt_audit: AuditTag | None
        notes: list[MemberProfileNote]

    q_inc = (
        pgd.select(MemberProfile)
        .include(pgd.include(MemberProfileNote, alias="notes"))
        .into(_ProfileWithNotesModel)
    )
    inc_target = hydration_target(q_inc)
    assert isinstance(inc_target, NestedIntoTarget)
    scalars_by_name = {s.field_name: s for s in inc_target.plan.scalars}
    for col_name in ("prefs", "opt_prefs", "audit", "opt_audit"):
        leaf = scalars_by_name[col_name]
        assert leaf.post is not None
        assert leaf.post[1] is not None

    # Root-level scalar jsonb col resolved from a joined table (`is_root=True`, `all_sources[1:]`)
    class _FlatNoteWithProfileJsonb(BaseModel):
        member_profile_note_id: int
        body: str
        prefs: ProfilePrefs
        audit: AuditTag

    q_joined_flat = (
        pgd.select(MemberProfileNote).join(MemberProfile).into(_FlatNoteWithProfileJsonb)
    )
    jf_target = hydration_target(q_joined_flat)
    assert isinstance(jf_target, NestedIntoTarget)
    jf_scalars = {s.field_name: s for s in jf_target.plan.scalars}
    assert jf_scalars["prefs"].post is not None
    assert jf_scalars["prefs"].post[1] is not None
    assert jf_scalars["audit"].post is not None
    assert jf_scalars["audit"].post[1] is not None

    # Nested child model on non-root joined source (`is_root=False`) with jsonb column
    class _ProfileChildDto(BaseModel):
        member_profile_id: int
        prefs: ProfilePrefs
        audit: AuditTag

    class _NoteWithProfileChild(BaseModel):
        member_profile_note_id: int
        member_profile: _ProfileChildDto

    q_joined_nested = pgd.select(MemberProfileNote).join(MemberProfile).into(_NoteWithProfileChild)
    jn_target = hydration_target(q_joined_nested)
    assert isinstance(jn_target, NestedIntoTarget)
    child_scalars = {
        s.field_name: s for s in dict(jn_target.plan.children)["member_profile"].scalars
    }
    assert child_scalars["prefs"].post is not None
    assert child_scalars["prefs"].post[1] is not None
    assert child_scalars["audit"].post is not None
    assert child_scalars["audit"].post[1] is not None

    # Non-root child model with nested model field matched by columns (not table name or jsonb col)
    class _RegionSummary(BaseModel):
        parent_region_id: int | None
        code: str

    class _DormWithRegionAliasField(BaseModel):
        dormitory_id: int
        geo: _RegionSummary

    class _RoomWithNestedGeo(BaseModel):
        room_id: int
        dormitory: _DormWithRegionAliasField

    q_deep = pgd.select(Room).join(Dormitory).join(Region).into(_RoomWithNestedGeo)
    assert isinstance(hydration_target(q_deep), NestedIntoTarget)
