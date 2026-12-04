from dataclasses import dataclass
from datetime import UTC, datetime
from enum import IntEnum
from typing import Annotated, Any, ClassVar
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.query import compile_stage_batch


class LowerTag(pg.TypeDecorator[str, str]):
    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().lower()

    def process_result_value(self, value: str) -> str:
        return value.lower()


class BnKind(IntEnum):
    ALPHA = 1
    BETA = 2


class BnKindType(pg.TypeTable, enum=BnKind):
    bn_kind_type_id: Col[BnKind] = pg.pk()


class BnItem(pg.Table):
    bn_item_id: Col[int] = pg.pk(default=pg.identity())
    public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
    sku: Col[Annotated[str, LowerTag()]] = pg.col(unique=True)
    name: Col[str] = pg.col()
    qty: Col[int] = pg.col(default=0)
    note: Col[str | None] = pg.col()
    tags: Col[list[str]] = pg.col(default_factory=list)
    full_label: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    created_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_label, cls.sku.concat(":").concat(cls.name)),)


class BnItemStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    sku: Col[str] = pg.col()
    name: Col[str] = pg.col()
    qty: Col[pg.Int4] = pg.col(default=0)
    extra: Col[str | None] = pg.col(default=None)
    computed: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.computed, cls.sku.concat(cls.name)),)


class BnBadStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    sku: Col[int] = pg.col()
    name: Col[str] = pg.col()


class BnStiRoot(pg.Table):
    bn_sti_root_id: Col[int] = pg.pk(default=pg.identity())
    bn_kind_type_id: Col[BnKind] = pg.discriminator(BnKindType.bn_kind_type_id)
    title: Col[str] = pg.col()


class BnStiAlpha(BnStiRoot, variant=BnKind.ALPHA):
    detail: Col[str | None] = pg.col(default=None)


class BnCtiRoot(pg.Table):
    bn_cti_root_id: Col[int] = pg.pk(default=pg.identity())
    bn_kind_type_id: Col[BnKind] = pg.discriminator(BnKindType.bn_kind_type_id)
    title: Col[str] = pg.col()


class BnCtiSub(BnCtiRoot, joined=True, variant=BnKind.BETA):
    score: Col[int] = pg.col()


class BnOptionalOnly(pg.Table):
    bn_optional_only_id: Col[int] = pg.pk(default=pg.identity())
    label: Col[str | None] = pg.col()


@dataclass(frozen=True, kw_only=True, slots=True)
class ItemDto:
    sku: str
    name: str
    qty: int = 1


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtraItemDto:
    sku: str
    name: str
    scratch: str


@dataclass(frozen=True, kw_only=True, slots=True)
class KeyOnlyDto:
    sku: str


class DuckBaseModel:
    model_fields: ClassVar[dict[str, object]] = {"sku": object(), "name": object()}

    def __init__(self, *, sku: str, name: str) -> None:
        self.sku = sku
        self.name = name


def test_insert_values_by_name_all_sources_and_overrides() -> None:
    # 1. @dataclass + nullable default=UNSET column omitted + TypeDecorator bound
    c_dc = pg.compile(pg.insert(BnItem).values(ItemDto(sku="  A1 ", name="Alpha"), by_name=True))
    assert 'INSERT INTO "bn_item" ("sku", "name", "qty", "tags")' in c_dc.sql
    assert '"note"' not in c_dc.sql
    assert '"public_id"' not in c_dc.sql

    # 2. Duck-typed Pydantic v2 BaseModel + overrides (currval, param, UNSET)
    c_bm = pg.compile(
        pg.insert(BnItem).values(
            DuckBaseModel(sku="B1", name="Beta"),
            by_name=True,
            qty=pg.currval(BnItem.bn_item_id),
            note=pg.param("note_p", str),
            tags=pg.UNSET,
        )
    )
    assert "currval(pg_get_serial_sequence('\"bn_item\"', 'bn_item_id'))" in c_bm.sql
    assert '"note"' in c_bm.sql

    # 3. Mapping + exclude + override replacing source field
    c_map = pg.compile(
        pg.insert(BnItem).values(
            {"sku": "C1", "name": "Old", "scratch": "drop"},
            by_name=True,
            exclude=("scratch",),
            name="Gamma",
        )
    )
    assert 'INSERT INTO "bn_item" ("sku", "name", "qty", "tags")' in c_map.sql

    # 4. Create (same-table and cross-table)
    c_create_same = pg.compile(
        pg.insert(BnItem).values(pg.Create(BnItem, sku="D1", name="Delta"), by_name=True)
    )
    assert '"sku", "name"' in c_create_same.sql

    c_create_cross = pg.compile(
        pg.insert(BnItem).values(
            pg.Create(BnItemStage, sku="E1", name="Eps", extra="x"),
            by_name=True,
            exclude=(BnItemStage.extra,),
        )
    )
    assert '"extra"' not in c_create_cross.sql

    # 5. Table sources: same-table hydrated (skips identity & server_managed) & cross-table
    hydrated = BnItem(
        bn_item_id=99,
        sku="F1",
        name="Fox",
        note=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    c_same_tbl = pg.compile(pg.insert(BnItem).values(hydrated, by_name=True))
    assert '"bn_item_id"' not in c_same_tbl.sql
    assert '"created_at"' not in c_same_tbl.sql

    c_cross_tbl = pg.compile(
        pg.insert(BnItem).values(
            BnItemStage(sku="G1", name="Golf", qty=4),
            by_name=True,
            exclude=("extra",),
        )
    )
    assert '"sku", "name", "qty", "tags"' in c_cross_tbl.sql

    # 6. STI variant and disjoint CTI subtype auto-inject discriminator
    @dataclass(frozen=True, kw_only=True, slots=True)
    class StiDto:
        title: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class CtiDto:
        title: str
        score: int

    assert (
        '"bn_kind_type_id"'
        in pg.compile(pg.insert(BnStiAlpha).values(StiDto(title="x"), by_name=True)).sql
    )
    assert (
        '"bn_kind_type_id"'
        in pg.compile(pg.insert(BnCtiSub).values(CtiDto(title="y", score=5), by_name=True)).sql
    )


def test_insert_many_by_name_all_sources_fast_path_and_stage() -> None:
    # 1. @dataclass batch uses UNNEST on scalar tables & handles default_factory/TypeDecorator
    stage_q = pg.compile(
        pg.insert_many(
            BnItemStage,
            [ItemDto(sku="A1", name="Alpha", qty=2), ItemDto(sku="B1", name="Beta", qty=3)],
            by_name=True,
        )
    )
    assert "FROM unnest(" in stage_q.sql
    dc_q = pg.compile(
        pg.insert_many(
            BnItem,
            [ItemDto(sku=" A1 ", name="Alpha", qty=2), ItemDto(sku="B1", name="Beta", qty=3)],
            by_name=True,
        )
    )
    assert '"bn_item" ("sku", "name", "qty", "tags")' in dc_q.sql

    # 2. Duck-typed BaseModel batch
    bm_q = pg.compile(
        pg.insert_many(
            BnItem,
            [DuckBaseModel(sku="A", name="One"), DuckBaseModel(sku="B", name="Two")],
            by_name=True,
        )
    )
    assert '"bn_item" ("sku", "name", "qty", "tags")' in bm_q.sql

    # 3. Mapping batch: homogeneous + heterogeneous sparse keys (factory/default/sql/nullable)
    hom_q = pg.compile(
        pg.insert_many(
            BnItem,
            [{"sku": "A", "name": "One"}, {"sku": "B", "name": "Two"}],
            by_name=True,
        )
    )
    assert hom_q.shape_hash == bm_q.shape_hash

    now = datetime(2026, 6, 1, tzinfo=UTC)
    sparse_q = pg.compile(
        pg.insert_many(
            BnItem,
            [
                {"sku": "A", "name": "One"},
                {
                    "sku": "B",
                    "name": "Two",
                    "qty": 9,
                    "tags": ["x"],
                    "note": "hi",
                    "created_at": now,
                },
            ],
            by_name=True,
        )
    )
    assert "DEFAULT" in sparse_q.sql

    # 4. Create batch (same-table & cross-table)
    cr_q = pg.compile(
        pg.insert_many(
            BnItem,
            [pg.Create(BnItem, sku="A", name="One"), pg.Create(BnItem, sku="B", name="Two", qty=5)],
            by_name=True,
        )
    )
    assert '"sku", "name", "qty", "tags"' in cr_q.sql

    cr_cross_q = pg.compile(
        pg.insert_many(
            BnItem,
            [pg.Create(BnItemStage, sku="A", name="One", extra="x")],
            by_name=True,
            exclude=("extra",),
        )
    )
    assert '"extra"' not in cr_cross_q.sql

    # 5. Table batch (same-table + cross-table + mixed omitted)
    tbl_q = pg.compile(
        pg.insert_many(
            BnItem,
            [
                BnItem(sku="A", name="One", note=None),
                BnItem(
                    bn_item_id=5,
                    sku="B",
                    name="Two",
                    note="n",
                    created_at=now,
                ),
            ],
            by_name=True,
        )
    )
    assert '"bn_item_id"' not in tbl_q.sql

    class BnDated(pg.Table):
        bn_dated_id: Col[int] = pg.pk(default=pg.identity())
        sku: Col[str] = pg.col()
        ts: Col[datetime] = pg.col(default=pg.now())

    class BnDatedStage(pg.Table, temp=True):
        sku: Col[str] = pg.col()
        ts: Col[datetime] = pg.col(default=pg.now())

    mixed_tbl_q = pg.compile(
        pg.insert_many(
            BnDated,
            [BnDatedStage(sku="A"), BnDatedStage(sku="B", ts=now)],
            by_name=True,
        )
    )
    assert '"ts"' in mixed_tbl_q.sql

    # 6. STI variant batch auto-injects fixed variant
    @dataclass(frozen=True, kw_only=True, slots=True)
    class StiDto:
        title: str

    sti_q = pg.compile(pg.insert_many(BnStiAlpha, [StiDto(title="t1")], by_name=True))
    assert '"bn_kind_type_id"' in sti_q.sql

    # 7. Empty insert_many(..., by_name=True) builds cleanly; compile raises ValueError
    empty_stmt = pg.insert_many(BnItem, [], by_name=True)
    with pytest.raises(ValueError, match="at least 1 row"):
        pg.compile(empty_stmt)

    # 8. compile_stage_batch(..., by_name=True, exclude=...) & empty stage
    batch = compile_stage_batch(
        BnItemStage,
        [ExtraItemDto(sku="S1", name="One", scratch="drop")],
        by_name=True,
        exclude=("scratch",),
        index_on=(BnItemStage.sku,),
        analyze=True,
    )
    assert len(batch) == 4
    assert "FROM unnest(" in batch[1].sql

    empty_batch = compile_stage_batch(BnItemStage, [], by_name=True, analyze=False)
    assert len(empty_batch) == 1

    # 9. Normal InsertMany with TypeDecorator fast/slow paths
    typed_many = pg.compile(pg.insert_many(BnItem, [BnItem(sku="  X ", name="Ex", note=None)]))
    assert '"bn_item" ("sku", "name", "qty", "note", "tags")' in typed_many.sql


def test_on_conflict_do_update_by_name_both_orders_and_partial_payloads() -> None:
    # 1. Insert.values(Table).on_conflict_do_update(..., by_name=True, exclude=...) skips uuidv7()
    q1 = pg.compile(
        pg.insert(BnItem)
        .values(BnItem(sku="A", name="Alpha", qty=2, note=None))
        .on_conflict_do_update(BnItem.sku, by_name=True, exclude=(BnItem.qty,))
    )
    assert '"public_id"' not in q1.sql
    assert '"bn_item_id"' not in q1.sql
    assert '"created_at"' not in q1.sql
    assert '"full_label"' not in q1.sql
    assert '"qty" = EXCLUDED' not in q1.sql
    assert '"name" = EXCLUDED."name"' in q1.sql
    assert '"note" = EXCLUDED."note"' in q1.sql

    # 2. Reversed order: .on_conflict_do_update(..., by_name=True).values(Table) matches exact SQL!
    q2 = pg.compile(
        pg.insert(BnItem)
        .on_conflict_do_update(BnItem.sku, by_name=True, exclude=("qty",))
        .values(BnItem(sku="A", name="Alpha", qty=2, note=None))
    )
    assert q2.sql == q1.sql

    # 3. Partial Create & partial DTO payloads NEVER overwrite omitted Python-defaulted cols!
    q_create = pg.compile(
        pg.insert(BnItem)
        .values(pg.Create(BnItem, sku="A", name="Alpha", note=None))
        .on_conflict_do_update(BnItem.sku, by_name=True)
    )
    upd_part = q_create.sql.split("DO UPDATE SET")[1]
    assert '"name" = EXCLUDED."name"' in upd_part
    assert '"qty"' not in upd_part
    assert '"tags"' not in upd_part
    assert '"public_id"' not in upd_part

    q_dto_rev = pg.compile(
        pg.insert(BnItem)
        .on_conflict_do_update(BnItem.sku, by_name=True)
        .values(DuckBaseModel(sku="A", name="Alpha"), by_name=True)
    )
    assert 'DO UPDATE SET "name" = EXCLUDED."name"' in q_dto_rev.sql

    # 4. InsertMany + by_name=True (both Table rows and DTO rows) + explicit overrides + UNSET
    q_many_tbl = pg.compile(
        pg.insert_many(BnItem, [BnItem(sku="A", name="Alpha", note=None)]).on_conflict_do_update(
            BnItem.sku,
            by_name=True,
            exclude=(BnItem.tags,),
            qty=BnItem.qty + 1,
            note=pg.UNSET,
            assignments=[BnItem.name.to(pg.excluded(BnItem.name))],
            update_cols=(BnItem.name,),
            preserve=(),
        )
    )
    upd_many = q_many_tbl.sql.split("DO UPDATE SET")[1]
    assert '"public_id"' not in upd_many
    assert '"tags"' not in upd_many
    assert '"qty" = "bn_item"."qty" + $' in upd_many

    q_many_dto = pg.compile(
        pg.insert_many(
            BnItem, [DuckBaseModel(sku="A", name="Alpha")], by_name=True
        ).on_conflict_do_update(BnItem.sku, by_name=True)
    )
    assert 'DO UPDATE SET "name" = EXCLUDED."name"' in q_many_dto.sql

    # 5. Reversed order fails if 0 sets remain, succeeds if explicit set present
    with pytest.raises(pg.QueryBuildError, match="matched 0 columns"):
        pg.insert(BnOptionalOnly).on_conflict_do_update(
            BnOptionalOnly.bn_optional_only_id, by_name=True
        ).values({}, by_name=True)

    q_keep_explicit = pg.compile(
        pg.insert(BnOptionalOnly)
        .on_conflict_do_update(BnOptionalOnly.bn_optional_only_id, by_name=True, label="kept")
        .values({}, by_name=True)
    )
    assert '"label" = $' in q_keep_explicit.sql

    # Empty InsertMany with on_conflict_do_update(by_name=True) builds cleanly
    stmt_empty = pg.insert_many(BnItem, [], by_name=True).on_conflict_do_update(
        BnItem.sku, by_name=True
    )
    assert stmt_empty._on_conflict is not None


def test_insert_and_conflict_by_name_error_guards() -> None:
    dto = ItemDto(sku="A", name="Alpha")
    wrong_dto: Any = dto
    wrong_create: Any = pg.Create(BnItemStage, sku="A", name="Alpha")
    bad_exclude: Any = "qty"

    # Insert.values guards
    with pytest.raises(pg.QueryBuildError, match="require by_name=True"):
        pg.insert(BnItem).values(BnItem(sku="A", name="Alpha", note=None), exclude=("qty",))  # type: ignore[call-overload] # ty: ignore[no-matching-overload]
    with pytest.raises(pg.QueryBuildError, match="require by_name=True"):
        pg.insert(BnItem).values(BnItem(sku="A", name="Alpha", note=None), qty=2)  # type: ignore[call-overload] # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="pass by_name=True"):
        pg.insert(BnItem).values(wrong_dto)
    with pytest.raises(TypeError, match=r"got Create\[BnItemStage\]"):
        pg.insert(BnItem).values(wrong_create)
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        pg.insert(BnItem).values(dto, by_name=True, exclude=bad_exclude)
    with pytest.raises(pg.QueryBuildError, match="Unknown exclude column"):
        pg.insert(BnItem).values(dto, by_name=True, exclude=("bogus",))
    with pytest.raises(pg.QueryBuildError, match="Unknown override column"):
        pg.insert(BnItem).values(dto, by_name=True, bogus=1)
    with pytest.raises(pg.QueryBuildError, match="generated column"):
        pg.insert(BnItem).values(dto, by_name=True, full_label="bad")
    with pytest.raises(pg.QueryBuildError, match="does not match a writable column"):
        pg.insert(BnItem).values(ExtraItemDto(sku="A", name="Alpha", scratch="x"), by_name=True)
    with pytest.raises(pg.QueryBuildError, match="does not match a writable column"):
        pg.insert(BnItem).values({"sku": "A", "name": "Alpha", "full_label": "x"}, by_name=True)
    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.insert(BnItem).values(BnBadStage(sku=123, name="Alpha"), by_name=True)
    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.insert(BnItem).values(pg.Create(BnBadStage, sku=123, name="Alpha"), by_name=True)
    with pytest.raises(pg.QueryBuildError, match="missing required cols"):
        pg.insert(BnItem).values(KeyOnlyDto(sku="A"), by_name=True)
    with pytest.raises(pg.QueryBuildError, match="unsupported source type"):
        pg.insert(BnItem).values(42, by_name=True)
    with pytest.raises(pg.QueryBuildError, match="unsupported source type"):
        pg.insert(BnItem).values(ItemDto, by_name=True)

    # insert_many guards
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.insert_many(BnItem, [], exclude=("qty",))  # type: ignore[call-overload] # ty: ignore[no-matching-overload]
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        pg.insert_many(BnItem, [], by_name=True, exclude=bad_exclude)
    with pytest.raises(TypeError, match="pass by_name=True"):
        pg.insert_many(BnItem, [wrong_dto])
    with pytest.raises(pg.QueryBuildError, match="expected homogeneous BnItemStage"):
        pg.insert_many(
            BnItem,
            [BnItemStage(sku="A", name="One"), BnItem(sku="B", name="Two", note=None)],
            by_name=True,
        )
    with pytest.raises(pg.QueryBuildError, match=r"expected Create\[BnItem\]"):
        pg.insert_many(
            BnItem,
            [pg.Create(BnItem, sku="A", name="One"), pg.Create(BnItemStage, sku="B", name="Two")],
            by_name=True,
        )
    with pytest.raises(pg.QueryBuildError, match="expected homogeneous Mapping"):
        pg.insert_many(BnItem, [{"sku": "A", "name": "One"}, dto], by_name=True)
    with pytest.raises(pg.QueryBuildError, match="expected homogeneous ItemDto"):
        pg.insert_many(BnItem, [dto, DuckBaseModel(sku="B", name="Two")], by_name=True)
    with pytest.raises(pg.QueryBuildError, match="unsupported source type"):
        pg.insert_many(BnItem, [42], by_name=True)
    with pytest.raises(pg.QueryBuildError, match="matched 0 columns"):
        pg.insert_many(BnOptionalOnly, [{"label": "x"}], by_name=True, exclude=("label",))
    with pytest.raises(pg.QueryBuildError, match="missing required column 'name'"):
        pg.compile(
            pg.insert_many(BnItem, [{"sku": "A", "name": "One"}, {"sku": "B"}], by_name=True)
        )

    # compile_stage_batch guards
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        compile_stage_batch(BnItemStage, [], exclude=("extra",))  # type: ignore[call-overload] # ty: ignore[no-matching-overload]
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        compile_stage_batch(BnItemStage, [], by_name=True, exclude=bad_exclude)

    # on_conflict_do_update guards
    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.insert(BnItem).on_conflict_do_update(BnItemStage.sku, name="x")
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.insert(BnItem).on_conflict_do_update(BnItem.sku, exclude=("qty",), name="x")
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        pg.insert(BnItem).on_conflict_do_update(BnItem.sku, by_name=True, exclude=bad_exclude)
    with pytest.raises(pg.QueryBuildError, match="Unknown exclude column"):
        pg.insert(BnItem).on_conflict_do_update(BnItem.sku, by_name=True, exclude=("bogus",))
