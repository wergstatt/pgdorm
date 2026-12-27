import dataclasses
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.model import Box, FkOptions, Point, resolve_pg_type
from tests.test_support.dorm import (
    DORM_CORE_TABLES,
    Bath,
    Booking,
    BookingStatusType,
    CardPayment,
    CleaningTask,
    Code,
    DoorEventDefault,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    PaymentMethodType,
    Region,
    Room,
    RoomCategoryType,
    RoomFixture,
    SecurityDeskLog,
    SecurityShift,
    SpeciesType,
    StageGuestFeed,
    Task,
    TaskKindType,
)
from tests.test_support.model_fixtures import ProfilePrefs


def test_registry_freeze_locks_sti_and_cti_against_late_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for tbl in (Payment, RoomFixture, Bath, DoorEventDefault):
        monkeypatch.setattr(tbl, "__pg_frozen__", tbl.__pg_frozen__)

    reg = pgd.Registry(PaymentMethodType, CardPayment, Payment).register(
        RoomFixture, Bath, DoorEventDefault
    )
    frozen = reg.freeze()
    assert isinstance(frozen, pgt.FrozenRegistry)
    assert frozen.get("payment", schema="desk") is Payment
    assert frozen.get("bath", schema="ops") is Bath
    assert len(frozen.ir_specs) == 4  # DoorEventDefault is read_only so omitted from DDL IR
    assert "<svg" in frozen.to_svg_erd()

    with pytest.raises(KeyError, match="missing_tbl"):
        frozen.get("missing_tbl")

    # Late STI variant registration MUST fail loudly after freeze()
    with pytest.raises(pgd.SchemaLintError, match="frozen table"):

        class RegVarB(Payment, variant=PaymentMethodType.CARD):
            val_b: pgd.Col[int] = pgd.col()

    # Registering after freeze, abstract mixin, or duplicate physical table name rejected
    with pytest.raises(pgd.SchemaLintError, match="already-frozen"):
        reg.register(Region)
    with pytest.raises(pgd.SchemaLintError, match="concrete"):
        pgd.Registry().register(SecurityDeskLog)

    monkeypatch.setattr(Dormitory, "__pg_table__", Region.__pg_table__)
    with pytest.raises(pgd.SchemaLintError, match="Duplicate physical table"):
        pgd.Registry(Region, Dormitory).freeze()


def test_strict_naming_and_anti_duplication_guardrails(monkeypatch: pytest.MonkeyPatch) -> None:
    # G1a: Explicit name= override forbidden
    with pytest.raises(pgd.SchemaLintError, match="name="):

        class Overridden(pgd.Table, name="custom_name", schema="public"):
            custom_name_id: pgd.Col[int] = pgd.pk()

    # G1b: Non-TypeTable ending in Type forbidden
    with pytest.raises(pgd.SchemaLintError, match="TypeTable"):

        class WidgetType(pgd.Table, schema="public"):
            widget_type_id: pgd.Col[int] = pgd.pk()

    # G1c: TypeTable NOT ending in Type forbidden
    with pytest.raises(pgd.SchemaLintError, match="must end with `Type`"):

        class MissingSuffix(pgd.TypeTable, schema="public"):
            X = 1

    # G6a: Reserved internal schemas (`_pgdm`, `_pgdc`) forbidden for user tables
    with pytest.raises(pgd.SchemaLintError, match="reserved"):

        class UserLedger(pgd.Table, schema="_pgdm"):
            user_ledger_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match="reserved"):

        class UserCodeGraph(pgd.Table, schema="_pgdc"):
            user_code_graph_id: pgd.Col[int] = pgd.pk()

    # Duplicate index and constraint definitions on a single table
    with pytest.raises(pgd.SchemaLintError, match="Duplicate index name"):

        class DupIdxTbl(pgd.Table, schema="public"):
            dup_idx_tbl_id: pgd.Col[int] = pgd.pk()
            a: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.a), pgd.Index(cls.a))

    with pytest.raises(pgd.SchemaLintError, match="Duplicate constraint name"):

        class DupConTbl(pgd.Table, schema="public"):
            dup_con_tbl_id: pgd.Col[int] = pgd.pk()
            a: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Unique(cls.a), pgd.Unique(cls.a))

    # Different tables receive distinct auto-hashed index names
    assert Room.__pg_resolved_indexes__[0].name != FrontDeskNote.__pg_resolved_indexes__[0].name
    assert pgd.to_svg_erd(Room, FrontDeskNote).startswith("<svg")

    # Cross-table schema-wide collision guard still fires if two tables share a resolved index name
    monkeypatch.setattr(FrontDeskNote, "__pg_resolved_indexes__", Room.__pg_resolved_indexes__)
    with pytest.raises(pgd.SchemaLintError, match="Duplicate index name"):
        pgd.to_svg_erd(Room, FrontDeskNote)
    monkeypatch.undo()

    # Auto-FK index is distinct and deterministic
    for tbl in (Region, Dormitory):
        monkeypatch.setattr(tbl, "__pg_frozen__", tbl.__pg_frozen__)
    pgd.Registry(Region, Dormitory).freeze()

    # G6b: Duplicate TypeTable in the same schema (same physical table name)
    monkeypatch.setattr(RoomCategoryType, "__pg_table__", SpeciesType.__pg_table__)
    with pytest.raises(pgd.SchemaLintError, match="Duplicate physical table"):
        pgd.model.validate_schema_set([SpeciesType, RoomCategoryType])


def test_to_svg_erd_focus_draws_excerpt_with_faded_neighbours() -> None:
    svg = pgd.to_svg_erd(Region, Dormitory, SecurityShift, focus=(Dormitory,))
    assert "ERD excerpt: dormitory" in svg
    assert 'class="ghost"' in svg
    assert ">parent_region_id<" not in svg
    assert "security_shift" not in svg


def test_order_tables_for_ddl_topo_sorts_deduplicates_sti_and_rejects_cycles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pgdorm.model import ResolvedForeignKey, order_tables_for_ddl

    # Arbitrary input order + STI variant deduplication:
    ordered, deferred = order_tables_for_ddl(
        (CleaningTask, Task, Room, Dormitory, TaskKindType, Region),
        default_schema="core",
    )
    assert set(ordered) == {TaskKindType, Region, Dormitory, Room, Task}
    assert ordered.index(Region) < ordered.index(Dormitory) < ordered.index(Room)
    assert ordered.index(Room) < ordered.index(Task)
    assert ordered.index(TaskKindType) < ordered.index(Task)
    assert deferred == ()
    sti_ordered, _ = order_tables_for_ddl(
        (CardPayment, Payment, PaymentMethodType),
        default_schema="desk",
    )
    assert sti_ordered == (PaymentMethodType, Payment)
    with pytest.raises(TypeError, match="abstract mixin"):
        order_tables_for_ddl((SecurityDeskLog,))

    # External FK parent not in the passed set is ignored cleanly:
    assert order_tables_for_ddl((Dormitory,)) == ((Dormitory,), ())
    assert order_tables_for_ddl((CleaningTask,)) == ((Task,), ())

    # Synthetic mutual FK cycle is broken deterministically via deferred_fks:
    cycle_fk = ResolvedForeignKey(
        name="fk_region_dormitory_id__dormitory",
        columns=("region_id",),
        ref_schema="core",
        ref_table="dormitory",
        ref_columns=("dormitory_id",),
    )
    monkeypatch.setattr(Region, "__pg_resolved_fks__", (cycle_fk,))
    cyc_ordered, cyc_deferred = order_tables_for_ddl((Region, Dormitory))
    assert cyc_ordered == (Region, Dormitory)
    assert cyc_deferred == ((Region, cycle_fk),)


def test_sti_variant_propagates_fks_indexes_checks_and_validates_conflicts() -> None:
    class StiFkRoot(pgd.Table, schema="public"):
        sti_fk_root_id: pgd.Col[int] = pgd.pk()
        booking_status_type_id: pgd.Col[BookingStatusType] = pgd.discriminator(BookingStatusType)
        note: pgd.Col[Annotated[str, "arbitrary_meta"]] = pgd.col(default="x")

    # Discriminated root with zero STI variants exercises build_inheritance_checks empty path.
    assert StiFkRoot._to_ir_spec().checks == ()

    class StiEmptyVar(StiFkRoot, variant=BookingStatusType.PENDING):
        pass

    assert StiEmptyVar().booking_status_type_id is BookingStatusType.PENDING

    class StiFkVarA(StiFkRoot, variant=BookingStatusType.CONFIRMED):
        species_type_id: pgd.Col[SpeciesType]
        shared_code: pgd.Col[Code]
        tag_code: pgd.Col[str] = pgd.col(index=True)
        amount: pgd.Col[int] = pgd.col()

    assert StiFkVarA.__pg_columns__["amount"].pg_type == "int8"
    with pytest.raises(pgd.SchemaLintError, match="amount"):

        class ConflictTypeVar(StiFkRoot, variant=BookingStatusType.CANCELLED):
            amount: pgd.Col[str] = pgd.col()

    before_create = pgd.Create(
        StiFkRoot, booking_status_type_id=BookingStatusType.CONFIRMED, amount=10
    ).to_dict()
    assert before_create["amount"] == 10

    # Variant B declares the same TypeTable FK (deduplicated), adds an FK to `shared_code`,
    # redeclares `tag_code` with `index=True` (deduplicated), redeclares `amount` (same type,
    # refreshing DTO cache), overrides `note`, and adds variant-scoped Check/Unique:
    class StiFkVarB(StiFkRoot, variant=BookingStatusType.CHECKED_IN):
        note: pgd.Col[str] = pgd.col()
        species_type_id: pgd.Col[SpeciesType]
        shared_code: pgd.Col[Code] = pgd.fk(Region.code, on_delete=pgd.enums.OnDelete.NO_ACTION)
        tag_code: pgd.Col[str] = pgd.col(index=True)
        amount: pgd.Col[int] = pgd.col()
        bonus_code: pgd.Col[str | None] = pgd.col(default=None)
        employee_code: pgd.Col[str] = pgd.col(unique=True)
        wing: pgd.Col[str]
        level: pgd.Col[int] = pgd.col(index=True)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Check(cls.level > 0),
                pgd.Unique(cls.wing, cls.level),
                pgd.Index(cls.wing, unique=True),
                pgd.Index(cls.wing, unique=True, where=cls.wing != ""),
            )

    after_create = pgd.Create(
        StiFkRoot,
        booking_status_type_id=BookingStatusType.CHECKED_IN,
        amount=10,
        bonus_code="VIP",
    ).to_dict()
    assert after_create["bonus_code"] == "VIP"
    assert pgd.Patch(StiFkRoot, bonus_code="X").to_dict() == {"bonus_code": "X"}
    assert StiFkRoot._to_ir_spec().checks

    fk_targets = {(fk.columns, fk.ref_table) for fk in StiFkRoot.__pg_resolved_fks__}
    assert (("booking_status_type_id",), "booking_status_type") in fk_targets
    assert (("species_type_id",), "species_type") in fk_targets
    assert (("shared_code",), "region") in fk_targets
    assert len(StiFkRoot.__pg_resolved_fks__) == 3
    assert any(ix.columns == ("tag_code",) for ix in StiFkRoot.__pg_resolved_indexes__)
    assert [ck.expr_sql for ck in StiFkRoot.__pg_resolved_checks__] == [
        "booking_status_type_id <> 3 OR (level > 0)"
    ]
    scoped = [(ix.columns, ix.where_sql) for ix in StiFkRoot.__pg_resolved_indexes__ if ix.unique]
    assert ("employee_code", "booking_status_type_id = 3") in [
        (cols[0], where) for cols, where in scoped if len(cols) == 1
    ]
    assert (("wing", "level"), "booking_status_type_id = 3") in scoped
    assert (("wing",), "booking_status_type_id = 3") in scoped
    assert any(
        cols == ("wing",)
        and where is not None
        and "booking_status_type_id = 3" in where
        and "wing" in where
        for cols, where in scoped
    )
    assert not StiFkRoot.__pg_columns__["employee_code"].unique
    assert any(
        ix.columns == ("level",) and not ix.unique for ix in StiFkRoot.__pg_resolved_indexes__
    )

    # Conflicting FK on a shared STI column raises SchemaLintError:
    with pytest.raises(pgd.SchemaLintError, match="conflicting foreign key target"):

        class ConflictVarC(StiFkRoot, variant=BookingStatusType.CHECKED_OUT):
            shared_code: pgd.Col[Code] = pgd.fk(
                Dormitory.code, on_delete=pgd.enums.OnDelete.NO_ACTION
            )


def test_explicit_fks_require_on_delete_and_type_table_auto_fk_defaults_restrict() -> None:
    with pytest.raises(TypeError, match="on_delete"):
        pgd.fk(Region)  # ty: ignore[missing-argument]

    with pytest.raises(TypeError, match="on_delete"):
        pgd.self_fk()  # ty: ignore[missing-argument]

    with pytest.raises(TypeError, match="on_delete"):
        pgd.ForeignKey(  # ty: ignore[missing-argument]
            (Region.region_id,), (Region.region_id,)
        )

    species_fk = next(fk for fk in Guest.__pg_resolved_fks__ if fk.columns == ("species_type_id",))
    assert species_fk.on_delete == "restrict"


def test_fk_column_naming_accepts_exact_and_role_prefixed_and_rejects_others() -> None:
    assert any(fk.columns == ("parent_region_id",) for fk in Region.__pg_resolved_fks__)
    assert any(fk.columns == ("primary_guest_id",) for fk in Booking.__pg_resolved_fks__)

    with pytest.raises(
        pgd.SchemaLintError, match="must be named 'region_id' or '<role>_region_id'"
    ):

        class BadEntityFk(pgd.Table, schema="public"):
            bad_entity_fk_id: pgd.Col[int] = pgd.pk()
            owner_id: pgd.Col[int] = pgd.fk(Region, on_delete=pgd.enums.OnDelete.RESTRICT)

    with pytest.raises(
        pgd.SchemaLintError, match="must be named 'bad_self_fk_id' or '<role>_bad_self_fk_id'"
    ):

        class BadSelfFk(pgd.Table, schema="public"):
            bad_self_fk_id: pgd.Col[int] = pgd.pk()
            parent_id: pgd.Col[int | None] = pgd.self_fk(
                on_delete=pgd.enums.OnDelete.SET_NULL, default=None
            )

    with pytest.raises(
        pgd.SchemaLintError,
        match="must be named 'species_type_id' or '<role>_species_type_id'",
    ):

        class BadTypeFk(pgd.Table, schema="public"):
            bad_type_fk_id: pgd.Col[int] = pgd.pk()
            species_id: pgd.Col[SpeciesType]


def test_fk_naming_rule_exempts_read_only_and_temp_tables_in_every_fk_form() -> None:
    """External (read-only) and staging (temp) shapes keep their names, whatever the FK form."""

    class LegacyStayMemo(pgd.Table, read_only=True, schema="public"):
        legacy_stay_memo_id: pgd.Col[int] = pgd.pk()
        author: pgd.Col[int]
        reply_to: pgd.Col[int | None] = pgd.self_fk(
            on_delete=pgd.enums.OnDelete.NO_ACTION,
            unique=pgd.enums.UniqueNulls.NOT_DISTINCT,
            defer=pgd.enums.DeferMode.DEFERRED,
            options=FkOptions(auto_index=False, enforced=False),
            default=None,
        )

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.ForeignKey(
                    (cls.author,),
                    (Guest.guest_id,),
                    on_delete=pgd.enums.OnDelete.NO_ACTION,
                    defer=pgd.enums.DeferMode.IMMEDIATE,
                ),
            )

    class StageStayMemoType(pgd.Table, temp=pgd.enums.OnCommit.DELETE_ROWS):
        author: pgd.Col[int]
        center: pgd.Col[Point] = pgd.col(default=Point(1, 2), index=True)
        bounds: pgd.Col[Box] = pgd.col(default=Box.from_bounds(0, 0, 10, 20), index=True)
        prefs: pgd.Col[ProfilePrefs] = pgd.jsonb(default=pgd.ServerDefault(sql="'{}'::jsonb"))
        prefs_with_factory: pgd.Col[ProfilePrefs] = pgd.jsonb(
            default=pgd.ServerDefault(sql="'{}'::jsonb"), default_factory=ProfilePrefs
        )
        prefs_client: pgd.Col[ProfilePrefs] = pgd.jsonb(
            default=pgd.ServerDefault(sql="'{}'::jsonb", client_factory=ProfilePrefs)
        )
        pt_arr: pgd.Col[list[Point]] = pgd.col(default_factory=list)
        bx_arr: pgd.Col[list[Box]] = pgd.col(default_factory=list)

        @classmethod
        def __preserved_constraints__(cls) -> tuple[str, ...]:
            return ("ck_legacy_keep",)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.ForeignKey(
                    (cls.author,),
                    (Guest.guest_id,),
                    on_delete=pgd.enums.OnDelete.NO_ACTION,
                ),
            )

    assert {fk.columns for fk in LegacyStayMemo.__pg_resolved_fks__} == {
        ("author",),
        ("reply_to",),
    }
    by_col = {fk.columns: fk for fk in LegacyStayMemo.__pg_resolved_fks__}
    assert by_col[("reply_to",)].deferrable is True
    assert by_col[("reply_to",)].initially_deferred is True
    assert by_col[("reply_to",)].auto_index is False
    assert by_col[("reply_to",)].enforced is False
    assert by_col[("author",)].deferrable is True
    assert by_col[("author",)].initially_deferred is False
    assert StageStayMemoType.__pg_preserved_constraints__ == ("ck_legacy_keep",)
    assert StageStayMemoType._to_ir_spec().preserved_constraints == ("ck_legacy_keep",)

    assert [fk.columns for fk in StageStayMemoType.__pg_resolved_fks__] == [("author",)]
    assert StageStayMemoType.__pg_temp_mode__ is pgd.enums.OnCommit.DELETE_ROWS
    assert StageStayMemoType.center.default_sql == "'(1.0,2.0)'::point"
    assert StageStayMemoType.bounds.default_sql == "'((10.0,20.0),(0.0,0.0))'::box"
    assert StageStayMemoType.prefs.default_sql == "'{}'::jsonb"
    assert StageStayMemoType.prefs.default is pgd.UNSET
    assert StageStayMemoType.prefs_with_factory.default_sql == "'{}'::jsonb"
    assert StageStayMemoType.prefs_client.default_sql == "'{}'::jsonb"
    gist_cols = {
        idx.columns: idx.using
        for idx in StageStayMemoType.__pg_resolved_indexes__
        if idx.columns in (("center",), ("bounds",))
    }
    assert gist_cols == {
        ("center",): pgd.enums.IndexMethod.GIST,
        ("bounds",): pgd.enums.IndexMethod.GIST,
    }
    row = StageStayMemoType(author=7)
    assert row.center == Point(1.0, 2.0)
    assert row.bounds == Box.from_bounds(0, 0, 10, 20)
    assert row.prefs_with_factory == ProfilePrefs()
    assert row.prefs_client == ProfilePrefs()
    assert row._pg_omitted_mask != 0
    explicit = StageStayMemoType(author=7, prefs=ProfilePrefs(theme="dark"))
    assert explicit.prefs == ProfilePrefs(theme="dark")
    dto = pgd.Create(StageStayMemoType, author=7)
    assert dto.prefs is pgd.UNSET
    from pgdorm.query._internal import CompiledDdl

    ddls = [d.sql for d in CompiledDdl.create_table_from_ir(StageStayMemoType._to_ir_spec())]
    assert any("prefs JSONB NOT NULL DEFAULT '{}'::jsonb" in s for s in ddls)
    assert any("USING gist (center)" in s for s in ddls)
    assert any("USING gist (bounds)" in s for s in ddls)
    # Geometric predicates & param slots compile with explicit casts for PG operator resolution
    assert (
        "cast($1 AS point)"
        in pgd.compile(
            pgd.select(StageStayMemoType).where(StageStayMemoType.bounds.contains(Point(5, 5)))
        ).sql
    )
    assert (
        "cast($1 AS point)"
        in pgd.compile(
            pgd.select(StageStayMemoType).where(
                StageStayMemoType.bounds.contains(pgd.param("pt", Point))
            )
        ).sql
    )
    assert (
        "@>"
        in pgd.compile(
            pgd.select(StageStayMemoType).where(
                StageStayMemoType.bounds.contains(Box.from_bounds(1, 1, 2, 2))
            )
        ).sql
    )
    assert (
        "cast($1 AS box)"
        in pgd.compile(
            pgd.select(StageStayMemoType).where(
                StageStayMemoType.center.contained_by(Box.from_bounds(0, 0, 10, 10))
            )
        ).sql
    )
    assert (
        "cast($1 AS box)"
        in pgd.compile(
            pgd.select(StageStayMemoType).where(
                StageStayMemoType.center.contained_by(pgd.param("vp", Box))
            )
        ).sql
    )
    assert (
        "<@"
        in pgd.compile(
            pgd.select(StageStayMemoType).where(
                StageStayMemoType.center.contained_by(StageStayMemoType.bounds)
            )
        ).sql
    )
    assert (
        "&&"
        in pgd.compile(
            pgd.select(StageStayMemoType).where(
                StageStayMemoType.bounds.overlaps(Box.from_bounds(0, 0, 5, 5))
            )
        ).sql
    )


def test_nullable_unique_requires_unique_nulls_and_emits_nulls_not_distinct() -> None:
    with pytest.raises(pgd.SchemaLintError, match="UNIQUE on nullable column"):

        class MissingNullsCol(pgd.Table, schema="public"):
            missing_nulls_col_id: pgd.Col[int] = pgd.pk()
            ext: pgd.Col[str | None] = pgd.col(unique=True, default=None)

    bad_unique: Any = "distinct"
    with pytest.raises(TypeError, match="bool or UniqueNulls"):
        pgd.col(unique=bad_unique)

    with pytest.raises(pgd.SchemaLintError, match="redundant when all UNIQUE columns are NOT NULL"):

        class RedundantNullsNotNull(pgd.Table, schema="public"):
            redundant_nulls_not_null_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col(unique=pgd.enums.UniqueNulls.DISTINCT)

    with pytest.raises(pgd.SchemaLintError, match="UNIQUE on nullable column"):

        class MissingNullsTableUnique(pgd.Table, schema="public"):
            missing_nulls_table_unique_id: pgd.Col[int] = pgd.pk()
            a: pgd.Col[str]
            b: pgd.Col[str | None] = pgd.col(default=None)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Unique(cls.a, cls.b),)

    with pytest.raises(pgd.SchemaLintError, match="UNIQUE on nullable column"):

        class MissingNullsUniqueIndex(pgd.Table, schema="public"):
            missing_nulls_unique_index_id: pgd.Col[int] = pgd.pk()
            a: pgd.Col[str]
            b: pgd.Col[str | None] = pgd.col(default=None)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.a, cls.b, unique=True),)


def test_pg18_keywords_and_non_snake_identifiers_rejected() -> None:
    with pytest.raises(pgd.SchemaLintError, match="cannot use PostgreSQL keyword 'order'"):

        class Order(pgd.Table, schema="public"):
            order_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match="cannot use PostgreSQL keyword 'user'"):

        class User(pgd.Table, schema="public"):
            user_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match="cannot use PostgreSQL keyword 'time'"):

        class BadTimeCol(pgd.Table, schema="public"):
            bad_time_col_id: pgd.Col[int] = pgd.pk()
            time: pgd.Col[str]

    with pytest.raises(pgd.SchemaLintError, match="cannot use PostgreSQL keyword 'values'"):

        class BadValuesCol(pgd.Table, schema="public"):
            bad_values_col_id: pgd.Col[int] = pgd.pk()
            values: pgd.Col[str]

    with pytest.raises(pgd.SchemaLintError, match="lowercase snake_case"):

        class BadUpperCol(pgd.Table, schema="public"):
            bad_upper_col_id: pgd.Col[int] = pgd.pk()
            CamelCol: pgd.Col[str]


def test_schema_set_collision_check_sees_partial_auto_fk_index_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    partial_name = pgd.index_name(Region, Region.parent_region_id, partial=True)

    monkeypatch.setattr(
        Dormitory,
        "__pg_resolved_indexes__",
        (dataclasses.replace(Room.__pg_resolved_indexes__[0], name=partial_name),),
    )
    with pytest.raises(pgd.SchemaLintError, match=f"Duplicate index name '{partial_name}'"):
        pgd.model.validate_schema_set([Region, Dormitory])


def test_explicit_schema_required_on_concrete_tables_and_type_tables() -> None:
    with pytest.raises(pgd.SchemaLintError, match=r'explicit `schema="\.\.\."` is required'):

        class NoSchemaTable(pgd.Table):
            no_schema_table_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match=r'explicit `schema="\.\.\."` is required'):

        class NoSchemaType(pgd.TypeTable):
            A = 1

    with pytest.raises(pgd.SchemaLintError, match=r'explicit `schema="\.\.\."` is required'):

        class BlankSchemaTable(pgd.Table, schema="   "):
            blank_schema_table_id: pgd.Col[int] = pgd.pk()

    assert Region.__pg_schema__ == "core"
    assert StageGuestFeed.__pg_schema__ is None


def test_schema_validation_guardrails_and_sti_dispatch() -> None:
    with pytest.raises(pgd.SchemaLintError, match="opclass"):
        pgd.Index.col(Region.code, opclass="text_pattern_ops) WHERE (1=1")

    with pytest.raises(pgd.SchemaLintError, match="secret=True"):

        class SecDef(pgd.Table, schema="public"):
            sec_def_id: pgd.Col[int] = pgd.pk()
            tok: pgd.Col[str] = pgd.col(secret=True, default="plain")

    with pytest.raises(pgd.SchemaLintError, match="Mutable default"):

        class MutDef(pgd.Table, schema="public"):
            mut_def_id: pgd.Col[int] = pgd.pk()
            buf: pgd.Col[bytes] = pgd.col(default=bytearray(b"x"))

    with pytest.raises(pgd.SchemaLintError, match="at least one column"):

        class EmptyPart(pgd.Table, schema="public"):
            empty_part_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(),)

    with pytest.raises(pgd.SchemaLintError, match="single table"):

        class CrossFk(pgd.Table, schema="public"):
            cross_fk_id: pgd.Col[int] = pgd.pk()
            region_id: pgd.Col[int]
            guest_id: pgd.Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        (cls.region_id, cls.guest_id),
                        (Region.region_id, Guest.guest_id),
                        on_delete=pgd.enums.OnDelete.CASCADE,
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match="63-byte"):

        class LongCol(pgd.Table, schema="public"):
            long_col_id: pgd.Col[int] = pgd.pk()
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: pgd.Col[str]
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: pgd.Col[str]

    with pytest.raises(pgd.SchemaLintError, match="Duplicate constraint name"):

        class LongArr(pgd.Table, schema="public"):
            long_arr_id: pgd.Col[int] = pgd.pk()
            matrix_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: pgd.Col[list[list[int]]]
            matrix_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: pgd.Col[list[list[int]]]

    with pytest.raises(pgd.SchemaLintError, match="nullable"):

        class NullPk(pgd.Table, schema="public"):
            null_pk_id: pgd.Col[int | None] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match=r"more than one pg\.discriminator"):

        class DualDisc(pgd.Table, schema="public"):
            dual_disc_id: pgd.Col[int] = pgd.pk()
            species_type_id: pgd.Col[SpeciesType] = pgd.discriminator(SpeciesType)
            payment_method_type_id: pgd.Col[PaymentMethodType] = pgd.discriminator(
                PaymentMethodType
            )

    with pytest.raises(ValueError, match="requires payment_method_type_id"):
        CardPayment(
            booking_id=1,
            amount=Decimal("5.00"),
            card_last4="4242",
            payment_method_type_id=PaymentMethodType.VOUCHER,  # ty: ignore[unknown-argument]
        )

    # STI root Create.to_model() dispatches to concrete variant subclass
    sti_model = pgd.Create(
        Payment,
        booking_id=1,
        amount=Decimal("10.00"),
        payment_method_type_id=PaymentMethodType.CARD,
        card_last4="4242",
    ).to_model()
    assert isinstance(sti_model, CardPayment)
    assert sti_model.card_last4 == "4242"


def test_guardrail_hints_and_unreferenced_id_column_lint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sharpened untyped JSON/JSONB error directs users to typed pg.jsonb() and removes stale CTI.
    with pytest.raises(
        pgd.SchemaLintError,
        match=r"Untyped JSON/JSONB.*Col\[MyModel\] = pg\.jsonb\(\).*normalized child tables",
    ) as json_exc:

        class JsonPayload(pgd.Table, schema="public"):
            json_payload_id: pgd.Col[int] = pgd.pk()
            payload: pgd.Col[dict[str, object]]

    assert "CTI" not in str(json_exc.value)

    # Full Dormitory schema passes cleanly.
    pgd.model.validate_schema_set(DORM_CORE_TABLES)

    # Single unreferenced external *_id column on one permanent table is allowed.
    str_resolved = resolve_pg_type(pgd.Col[str], col_origin=pgd.Col)
    int_resolved = resolve_pg_type(pgd.Col[int], col_origin=pgd.Col)
    int4_resolved = resolve_pg_type(pgd.Col[pgd.Int4], col_origin=pgd.Col)
    uuid_resolved = resolve_pg_type(pgd.Col[UUID], col_origin=pgd.Col)
    ext_col = pgd.Col(
        name="external_vendor_id", resolved=str_resolved, owner=Region, spec=pgd.col()
    )
    monkeypatch.setitem(Region.__pg_columns__, "external_vendor_id", ext_col)
    pgd.model.validate_schema_set([Region, Dormitory])

    # Repeating the same unreferenced *_id column across two permanent tables is rejected.
    ext_col_2 = pgd.Col(
        name="external_vendor_id", resolved=str_resolved, owner=Dormitory, spec=pgd.col()
    )
    monkeypatch.setitem(Dormitory.__pg_columns__, "external_vendor_id", ext_col_2)
    with pytest.raises(
        pgd.SchemaLintError,
        match=r"Unreferenced `\*_id` column 'external_vendor_id' repeats across permanent tables",
    ):
        pgd.model.validate_schema_set([Region, Dormitory])
    monkeypatch.undo()

    # Unreferenced *_id colliding with any permanent table PK (or TypeTable PK) is rejected
    # regardless of table registration order.
    unref_region_id = pgd.Col(name="region_id", resolved=int_resolved, owner=Guest, spec=pgd.col())
    monkeypatch.setitem(Guest.__pg_columns__, "region_id", unref_region_id)
    region_pk_match = (
        r"Guest\.region_id: unreferenced `\*_id` column matches primary key Region\.region_id"
    )
    with pytest.raises(pgd.SchemaLintError, match=region_pk_match):
        pgd.model.validate_schema_set([Region, Guest])
    with pytest.raises(pgd.SchemaLintError, match=region_pk_match):
        pgd.model.validate_schema_set([Guest, Region])
    monkeypatch.undo()

    unref_species_id = pgd.Col(
        name="species_type_id", resolved=int4_resolved, owner=Region, spec=pgd.col()
    )
    monkeypatch.setitem(Region.__pg_columns__, "species_type_id", unref_species_id)
    species_pk_match = (
        r"Region\.species_type_id: unreferenced `\*_id` column matches primary key "
        r"SpeciesType\.species_type_id"
    )
    with pytest.raises(pgd.SchemaLintError, match=species_pk_match):
        pgd.model.validate_schema_set([Region, SpeciesType])
    monkeypatch.undo()

    # Built-in pg.public_id() columns on multiple permanent tables are allowed.
    pub_col = pgd.Col(name="public_id", resolved=uuid_resolved, owner=Region, spec=pgd.public_id())
    monkeypatch.setitem(Region.__pg_columns__, "public_id", pub_col)
    pgd.model.validate_schema_set([Guest, Region])
    monkeypatch.undo()

    # temp=True and read_only=True tables are exempt from unreferenced *_id collision/repeat checks.
    temp_region_id = pgd.Col(
        name="region_id", resolved=int_resolved, owner=StageGuestFeed, spec=pgd.col()
    )
    ro_region_id = pgd.Col(
        name="region_id", resolved=int_resolved, owner=SecurityDeskLog, spec=pgd.col()
    )
    monkeypatch.setitem(StageGuestFeed.__pg_columns__, "region_id", temp_region_id)
    monkeypatch.setitem(SecurityDeskLog.__pg_columns__, "region_id", ro_region_id)
    pgd.model.validate_schema_set([Region, StageGuestFeed, SecurityDeskLog])
