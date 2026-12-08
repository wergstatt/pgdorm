from dataclasses import dataclass, field
from datetime import date
from typing import Annotated

import pytest
from pydantic import BaseModel

import pgdorm as pg
from pgdorm import Col, Range
from pgdorm.testing import TestDB
from tests.test_support.dorm import Booking, DoorEvent, Dormitory, Guest
from tests.test_support.factories import seed_full_dorm


@pytest.mark.xfail(
    strict=True,
    reason=(
        "create_partition interpolates for_values verbatim through simple-query DDL, "
        "executing injected DELETE FROM desk.booking and emptying desk.booking"
    ),
)
async def test_create_partition_rejects_injected_for_values_clause(dorm_db: TestDB) -> None:
    env = await seed_full_dorm(dorm_db)
    assert len(env.bookings) > 0

    with pytest.raises((pg.QueryBuildError, pg.SchemaLintError, ValueError)):
        await dorm_db.create_partition(
            DoorEvent,
            name="door_event_injected_bounds",
            for_values=(
                "FROM ('2026-05-01 00:00:00+00') TO ('2026-06-01 00:00:00+00'); "
                "DELETE FROM desk.booking; --"
            ),
        )

    remaining = await dorm_db.all(pg.select(Booking))
    assert len(remaining) == len(env.bookings)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "CustomType.pg_type is interpolated unquoted into CREATE TABLE DDL, "
        "creating an undeclared smuggled_col column in live PostgreSQL"
    ),
)
async def test_custom_type_rejects_ddl_fragment_injection(pg_db: TestDB) -> None:
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class CustomTypeTarget(pg.Table, schema=pg_db.schema):
            custom_type_target_id: Col[int] = pg.pk(default=pg.identity())
            payload: Col[
                Annotated[
                    str,
                    pg.CustomType(pg_type="text, smuggled_col text DEFAULT current_user"),
                ]
            ] = pg.col()

        await pg_db.create_all(CustomTypeTarget)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "TypeDecorator.impl with a custom: prefix bypasses type validation and "
        "injects an undeclared column into CREATE TABLE DDL in live PostgreSQL"
    ),
)
async def test_type_decorator_impl_rejects_ddl_fragment_injection(pg_db: TestDB) -> None:
    class InjectedDecorator(pg.TypeDecorator[str, str]):
        impl = "custom:text, dec_smuggled_col text DEFAULT current_user"

        def process_bind_param(self, value: str) -> str:
            return value

        def process_result_value(self, value: str) -> str:
            return value

    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class DecoratorTarget(pg.Table, schema=pg_db.schema):
            decorator_target_id: Col[int] = pg.pk(default=pg.identity())
            payload: Col[Annotated[str, InjectedDecorator()]]

        await pg_db.create_all(DecoratorTarget)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "pg.server_default interpolates unvalidated SQL verbatim into CREATE TABLE DDL, "
        "injecting an undeclared column into live PostgreSQL"
    ),
)
async def test_server_default_rejects_column_breakout_fragment(pg_db: TestDB) -> None:
    with pytest.raises((pg.SchemaLintError, ValueError)):  # noqa: PT012

        class DefaultBreakoutTarget(pg.Table, schema=pg_db.schema):
            default_breakout_target_id: Col[int] = pg.pk(default=pg.identity())
            label: Col[str] = pg.col(
                default=pg.server_default("'ok', smuggled_col text DEFAULT 'smuggled'")
            )

        await pg_db.create_all(DefaultBreakoutTarget)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "pg.Index(opclass=...) interpolates unvalidated SQL verbatim into CREATE INDEX DDL, "
        "injecting a WHERE clause that turns a full index into a partial index in live PostgreSQL"
    ),
)
async def test_index_opclass_rejects_raw_sql_fragment(pg_db: TestDB) -> None:
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class OpclassTarget(pg.Table, schema=pg_db.schema):
            opclass_target_id: Col[int] = pg.pk(default=pg.identity())
            label: Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(
                        cls.label,
                        opclass="text_pattern_ops) WHERE (label <> 'hidden'",
                    ),
                )

        await pg_db.create_all(OpclassTarget)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Two tables sharing a 63-byte NAMEDATALEN prefix pass Registry.freeze() and create_all(); "
        "PostgreSQL truncates both to one relation so inserts into the second table silently "
        "persist into and are read back from the first table"
    ),
)
async def test_schema_set_rejects_sixty_three_byte_table_name_collision(pg_db: TestDB) -> None:
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaOne(
            pg.Table, schema=pg_db.schema
        ):
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one_id: Col[int] = (
                pg.pk(default=pg.identity())
            )
            label: Col[str]

        class AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaTwo(
            pg.Table, schema=pg_db.schema
        ):
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two_id: Col[int] = (
                pg.pk(default=pg.identity())
            )
            label: Col[str]

        pg.Registry(
            AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaOne,
            AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaTwo,
        ).freeze()
        await pg_db.create_all(
            AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaOne,
            AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaTwo,
        )
        await pg_db.execute(
            pg.insert(AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaTwo).values(
                AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaTwo(
                    label="written_to_two"
                )
            )
        )
        leaked = await pg_db.all(
            pg.select(AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaOne)
        )
        assert leaked == []


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Pool.create_all() under PoolMode.TRANSACTION creates a session-lived "
        "ON COMMIT DELETE ROWS temp table instead of rejecting it"
    ),
)
async def test_transaction_pool_mode_rejects_delete_rows_temp_table_in_create_all(
    pg_db: TestDB,
) -> None:
    async with await pg.Pool.connect(
        pg_db.dsn,
        max_size=2,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
    ) as tx_pool:
        with pytest.raises((pg.QueryBuildError, pg.SchemaLintError)):  # noqa: PT012

            class SessionTempBuffer(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
                payload: Col[str]

            await tx_pool.create_all(SessionTempBuffer)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Combining pg.pk() with TemporalPrimaryKey silently drops PRIMARY KEY on the ID column "
        "in PostgreSQL, persisting duplicate ID rows while __pg_pk_order__ still names the ID"
    ),
)
async def test_dual_column_pk_and_temporal_primary_key_rejected(pg_db: TestDB) -> None:
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class DualKeySchedule(pg.Table, schema=pg_db.schema):
            dual_key_schedule_id: Col[int] = pg.pk(default=pg.identity())
            room_key: Col[int]
            stay: Col[Range[date]]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.TemporalPrimaryKey(cls.room_key, cls.stay),)

        await pg_db.create_all(DualKeySchedule)
        await pg_db.execute(
            pg.insert(DualKeySchedule).values(
                DualKeySchedule(
                    dual_key_schedule_id=1,
                    room_key=1,
                    stay=Range(lower=date(2026, 1, 1), upper=date(2026, 1, 5)),
                )
            )
        )
        await pg_db.execute(
            pg.insert(DualKeySchedule).values(
                DualKeySchedule(
                    dual_key_schedule_id=1,
                    room_key=2,
                    stay=Range(lower=date(2026, 1, 1), upper=date(2026, 1, 5)),
                )
            )
        )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "@pg.function(schema='_pgdorm') and @pg.trigger_function(schema='_pgdorm') bypass "
        "the _pgdorm schema reservation and create user routines inside _pgdorm in PostgreSQL"
    ),
)
async def test_routines_and_triggers_reject_reserved_pgdorm_schema(pg_db: TestDB) -> None:
    try:
        with pytest.raises(pg.SchemaLintError):  # noqa: PT012

            @pg.function(schema="_pgdorm", volatility=pg.enums.Volatility.IMMUTABLE)
            def reserved_schema_helper(val: pg.Arg[int]) -> int:
                return val + 1  # ty: ignore[invalid-explicit-return]

            @pg.trigger_function(schema="_pgdorm")
            def reserved_schema_trigger(tg: pg.TriggerContext[Guest]) -> pg.plpgsql.Body:
                return pg.plpgsql.block(pg.plpgsql.return_(tg.new))

            await pg_db.create_schema("_pgdorm", if_not_exists=True)
            async with pg_db.transaction() as tx:
                for ddl in reserved_schema_helper.to_ddl():
                    await tx._rust.execute_ddl(ddl)
                tr = pg.Trigger(
                    fn=reserved_schema_trigger,
                    timing=pg.enums.TriggerTiming.BEFORE,
                    events=(pg.enums.TriggerEvent.INSERT,),
                    for_each=pg.enums.TriggerLevel.ROW,
                )
                fn_ddl, _ = tr.compile_ddl(Guest)
                await tx._rust.execute_ddl(fn_ddl)
    finally:
        await pg_db.drop_schema("_pgdorm", if_exists=True, cascade=True)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "pg.col(secret=True, default=...) embeds the plaintext secret literal into "
        "CREATE TABLE DEFAULT DDL and pg_attrdef in PostgreSQL"
    ),
)
async def test_secret_column_rejects_plaintext_default_literal_in_ddl(pg_db: TestDB) -> None:
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class SecretDefaultVault(pg.Table, schema=pg_db.schema):
            secret_default_vault_id: Col[int] = pg.pk(default=pg.identity())
            api_token: Col[str] = pg.col(secret=True, default="plain-secret-in-ddl")

        ddls = await pg_db.create_all(SecretDefaultVault)
        assert all("plain-secret-in-ddl" not in sql for sql in ddls)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "pg.col(default=...) accepts mutable bytearray, BaseModel, and dataclass instances "
        "without isolation, so mutating one row corrupts subsequent rows persisted to PostgreSQL"
    ),
)
async def test_mutable_model_and_bytearray_defaults_rejected_without_default_factory(
    pg_db: TestDB,
) -> None:
    class MutablePrefs(BaseModel):
        tags: list[str] = []

    @dataclass
    class MutableBox:
        items: list[str] = field(default_factory=list)

    with pytest.raises((pg.SchemaLintError, ValueError)):  # noqa: PT012

        class MutableDefaultHolder(pg.Table, schema=pg_db.schema):
            mutable_default_holder_id: Col[int] = pg.pk(default=pg.identity())
            raw_buf: Col[bytes] = pg.col(default=bytearray(b"abc"))
            prefs: Col[pg.Jsonb[MutablePrefs]] = pg.col(default=MutablePrefs(tags=["init"]))
            box: Col[pg.Jsonb[MutableBox]] = pg.col(default=MutableBox(items=["x"]))

        await pg_db.create_all(MutableDefaultHolder)
        first = MutableDefaultHolder()
        second = MutableDefaultHolder()
        first.prefs.tags.append("corrupted")
        first.box.items.append("corrupted")
        inserted = await pg_db.one(
            pg.insert(MutableDefaultHolder).values(second).returning(MutableDefaultHolder)
        )
        assert inserted.prefs.tags == ["init"]
        assert inserted.box.items == ["x"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Duplicate inline+table FK, 63-byte column collisions, 63-byte 2D-array ndims check "
        "collisions, multi-table composite FKs, empty PartitionBy, single-col TemporalPrimaryKey, "
        "and nullable pg.pk() bypass SchemaLintError and fail only at PostgreSQL execution"
    ),
)
async def test_schema_lint_rejects_duplicate_fk_long_col_ndims_and_structural_errors(
    pg_db: TestDB,
) -> None:
    # 1. Duplicate inline FK + table-level ForeignKey produce identical auto_fk_ident (PG 42710)
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class LocalFkParent(pg.Table, schema=pg_db.schema):
            local_fk_parent_id: Col[int] = pg.pk(default=pg.identity())

        class DuplicateFkChild(pg.Table, schema=pg_db.schema):
            duplicate_fk_child_id: Col[int] = pg.pk(default=pg.identity())
            local_fk_parent_id: Col[int] = pg.fk(LocalFkParent, on_delete=pg.enums.OnDelete.CASCADE)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.local_fk_parent_id,),
                        (LocalFkParent.local_fk_parent_id,),
                        on_delete=pg.enums.OnDelete.CASCADE,
                    ),
                )

        await pg_db.create_all(LocalFkParent, DuplicateFkChild)

    # 2. Two columns sharing a 63-byte prefix collide in PostgreSQL (PG 42701)
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class CollidingLongColumns(pg.Table, schema=pg_db.schema):
            colliding_long_columns_id: Col[int] = pg.pk(default=pg.identity())
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: Col[str]
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: Col[str]

        await pg_db.create_all(CollidingLongColumns)

    # 3. Unclamped ck_<table>_<col>_ndims check names collide at 63 bytes in PostgreSQL (PG 42710)
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class CollidingArrayChecks(pg.Table, schema=pg_db.schema):
            colliding_array_checks_id: Col[int] = pg.pk(default=pg.identity())
            matrix_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: Col[list[list[int]]]
            matrix_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: Col[list[list[int]]]

        await pg_db.create_all(CollidingArrayChecks)

    # 4. Composite ForeignKey referencing columns from two different tables
    with pytest.raises(pg.SchemaLintError):

        class CrossTableCompositeFk(pg.Table, schema=pg_db.schema):
            cross_table_composite_fk_id: Col[int] = pg.pk(default=pg.identity())
            dormitory_id: Col[int]
            guest_id: Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.dormitory_id, cls.guest_id),
                        (Dormitory.dormitory_id, Guest.guest_id),
                        on_delete=pg.enums.OnDelete.CASCADE,
                    ),
                )

    # 5. Empty PartitionBy.range() compiles invalid PARTITION BY RANGE () (PG 42601)
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class EmptyPartitionKey(pg.Table, schema=pg_db.schema):
            empty_partition_key_id: Col[int] = pg.pk(default=pg.identity())

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.range(),)

        await pg_db.create_all(EmptyPartitionKey)

    # 6. Single-column TemporalPrimaryKey compiles invalid WITHOUT OVERLAPS (PG 42601)
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class SingleColTemporal(pg.Table, schema=pg_db.schema):
            stay: Col[Range[date]]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.TemporalPrimaryKey(cls.stay),)

        await pg_db.create_all(SingleColTemporal)

    # 7. Nullable primary key column allows None in Python but fails with PG 23502
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class NullablePkTable(pg.Table, schema=pg_db.schema):
            nullable_pk_table_id: Col[int | None] = pg.pk()
            label: Col[str]

        await pg_db.create_all(NullablePkTable)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "validate_schema_set keys temp tables by (schema, name) even though PostgreSQL places "
        "all temp tables in pg_temp, allowing colliding temp tables to silently no-op in create_all"
    ),
)
async def test_schema_set_rejects_colliding_temp_tables_across_schemas(pg_db: TestDB) -> None:
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        def _make_temp_a() -> type[pg.Table]:
            class SharedTemp(pg.Table, temp=True, schema="alpha_s"):
                first_col: Col[int]

            return SharedTemp

        def _make_temp_b() -> type[pg.Table]:
            class SharedTemp(pg.Table, temp=True, schema="beta_s"):
                second_col: Col[str]

            return SharedTemp

        first_temp = _make_temp_a()
        second_temp = _make_temp_b()

        pg.Registry(first_temp, second_temp).freeze()
        await pg_db.create_all(first_temp, second_temp)
