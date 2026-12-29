from datetime import date
from typing import Annotated

import pytest

import pgdorm as pgd
from pgdorm import Col
from pgdorm.testing import TestDB
from pgdorm.types import Range
from tests.test_support.dorm import Booking, DoorEvent, Dormitory, Guest
from tests.test_support.factories import seed_full_dorm


async def test_create_partition_rejects_injected_for_values_clause(dorm_db: TestDB) -> None:
    env = await seed_full_dorm(dorm_db)
    assert len(env.bookings) > 0

    with pytest.raises(
        (pgd.errors.QueryBuildError, pgd.errors.SchemaLintError, ValueError, TypeError)
    ):
        await dorm_db.create_partition(
            DoorEvent,
            name="door_event_injected_bounds",
            bounds=pgd.PartitionBounds.list("EAST'); DELETE FROM desk.booking; --"),
        )

    remaining = await dorm_db.all(pgd.select(Booking))
    assert len(remaining) == len(env.bookings)


async def test_custom_type_rejects_ddl_fragment_injection(pg_db: TestDB) -> None:
    with pytest.raises(pgd.errors.SchemaLintError):

        class CustomTypeTarget(pgd.Table, schema=pg_db.schema):
            custom_type_target_id: Col[int] = pgd.pk()
            payload: Col[
                Annotated[
                    str,
                    pgd.types.CustomType(pg_type="text, smuggled_col text DEFAULT current_user"),
                ]
            ] = pgd.col()


async def test_type_decorator_impl_rejects_ddl_fragment_injection(pg_db: TestDB) -> None:
    class InjectedDecorator(pgd.types.TypeDecorator[str, str]):
        impl = "custom:text, dec_smuggled_col text DEFAULT current_user"

        def process_bind_param(self, value: str) -> str:
            return value

        def process_result_value(self, value: str) -> str:
            return value

    with pytest.raises(pgd.errors.SchemaLintError):

        class DecoratorTarget(pgd.Table, schema=pg_db.schema):
            decorator_target_id: Col[int] = pgd.pk()
            payload: Col[Annotated[str, InjectedDecorator()]]


async def test_server_default_rejects_column_breakout_fragment(pg_db: TestDB) -> None:
    with pytest.raises((pgd.errors.SchemaLintError, ValueError)):

        class DefaultBreakoutTarget(pgd.Table, schema=pg_db.schema):
            default_breakout_target_id: Col[int] = pgd.pk()
            label: Col[str] = pgd.col(
                default=pgd.ServerDefault(sql="'ok', smuggled_col text DEFAULT 'smuggled'")
            )


@pytest.mark.negative_guardrail
async def test_server_default_accepts_quoted_punctuation_and_rejects_unquoted_tokens(
    pg_db: TestDB,
) -> None:
    class QuotedDefaultItem(pgd.Table, schema=pg_db.schema):
        quoted_default_item_id: Col[int] = pgd.pk()
        delim_label: Col[str] = pgd.col(
            default=pgd.func("coalesce", pgd.lit("a;b"), returns=str),
            server_managed=True,
        )
        comment_like: Col[str] = pgd.col(
            default=pgd.lit("foo--bar /* ok */"),
            server_managed=True,
        )

    await pg_db.create_all(QuotedDefaultItem)
    inserted = await pg_db.one(
        pgd.insert(QuotedDefaultItem).values(QuotedDefaultItem()).returning(QuotedDefaultItem)
    )
    assert inserted.delim_label == "a;b"
    assert inserted.comment_like == "foo--bar /* ok */"

    with pytest.raises(pgd.errors.SchemaLintError):

        class UnquotedCommentDefault(pgd.Table, schema=pg_db.schema):
            unquoted_comment_default_id: Col[int] = pgd.pk()
            bad: Col[str] = pgd.col(default=pgd.ServerDefault(sql="'a;b' -- injected"))


async def test_index_opclass_rejects_raw_sql_fragment(pg_db: TestDB) -> None:
    with pytest.raises(pgd.errors.SchemaLintError):

        class OpclassTarget(pgd.Table, schema=pg_db.schema):
            opclass_target_id: Col[int] = pgd.pk()
            label: Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.Index(
                        pgd.Index.col(
                            cls.label,
                            opclass="text_pattern_ops) WHERE (label <> 'hidden'",
                        ),
                    ),
                )


@pytest.mark.negative_guardrail
async def test_schema_set_rejects_sixty_three_byte_table_name_collision(pg_db: TestDB) -> None:
    with pytest.raises(pgd.errors.SchemaLintError, match="63-byte"):

        class AaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaOne(
            pgd.Table, schema=pg_db.schema
        ):
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one_id: Col[int] = (
                pgd.pk()
            )
            label: Col[str]


async def test_secret_column_rejects_plaintext_default_literal_in_ddl(pg_db: TestDB) -> None:
    with pytest.raises(pgd.errors.SchemaLintError):

        class SecretDefaultVault(pgd.Table, schema=pg_db.schema):
            secret_default_vault_id: Col[int] = pgd.pk()
            api_token: Col[str] = pgd.col(secret=True, default="plain-secret-in-ddl")


async def test_mutable_list_and_bytearray_defaults_rejected_without_default_factory(
    pg_db: TestDB,
) -> None:
    with pytest.raises((pgd.errors.SchemaLintError, ValueError)):

        class MutableDefaultHolder(pgd.Table, schema=pg_db.schema):
            mutable_default_holder_id: Col[int] = pgd.pk()
            raw_buf: Col[bytes] = pgd.col(default=bytearray(b"abc"))
            tags: Col[list[str]] = pgd.col(default=["init"])


async def test_schema_lint_rejects_duplicate_fk_long_col_ndims_and_structural_errors(
    pg_db: TestDB,
) -> None:
    # 1. Duplicate inline FK + table-level ForeignKey produce identical auto_fk_ident (PG 42710)
    with pytest.raises(pgd.errors.SchemaLintError):

        class DuplicateFkChild(pgd.Table, schema=pg_db.schema):
            duplicate_fk_child_id: Col[int] = pgd.pk()
            dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        (cls.dormitory_id,),
                        (Dormitory.dormitory_id,),
                        on_delete=pgd.enums.OnDelete.CASCADE,
                    ),
                )

    # 2. Two columns sharing a 63-byte prefix collide in PostgreSQL (PG 42701)
    with pytest.raises(pgd.errors.SchemaLintError):

        class CollidingLongColumns(pgd.Table, schema=pg_db.schema):
            colliding_long_columns_id: Col[int] = pgd.pk()
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: Col[str]
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: Col[str]

    # 3. Unclamped ck_<table>_<col>_ndims check names collide at 63 bytes in PostgreSQL (PG 42710)
    with pytest.raises(pgd.errors.SchemaLintError):

        class CollidingArrayChecks(pgd.Table, schema=pg_db.schema):
            colliding_array_checks_id: Col[int] = pgd.pk()
            matrix_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: Col[list[list[int]]]
            matrix_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: Col[list[list[int]]]

    # 4. Composite ForeignKey referencing columns from two different tables
    with pytest.raises(pgd.errors.SchemaLintError):

        class CrossTableCompositeFk(pgd.Table, schema=pg_db.schema):
            cross_table_composite_fk_id: Col[int] = pgd.pk()
            dormitory_id: Col[int]
            guest_id: Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        (cls.dormitory_id, cls.guest_id),
                        (Dormitory.dormitory_id, Guest.guest_id),
                        on_delete=pgd.enums.OnDelete.CASCADE,
                    ),
                )

    # 5. Empty PartitionBy.range() compiles invalid PARTITION BY RANGE () (PG 42601)
    with pytest.raises(pgd.errors.SchemaLintError):

        class EmptyPartitionKey(pgd.Table, schema=pg_db.schema):
            empty_partition_key_id: Col[int] = pgd.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(),)

    # 6. Single-column TemporalUnique compiles invalid WITHOUT OVERLAPS (PG 42601)
    with pytest.raises(pgd.errors.SchemaLintError):

        class SingleColTemporal(pgd.Table, schema=pg_db.schema):
            single_col_temporal_id: Col[int] = pgd.pk()
            stay: Col[Range[date]]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.TemporalUnique(cls.stay),)

    # 7. Nullable primary key column allows None in Python but fails with PG 23502
    with pytest.raises(pgd.errors.SchemaLintError):

        class NullablePkTable(pgd.Table, schema=pg_db.schema):
            nullable_pk_table_id: Col[int | None] = pgd.pk()
            label: Col[str]


@pytest.mark.negative_guardrail
async def test_schema_set_rejects_colliding_temp_tables_across_schemas(pg_db: TestDB) -> None:
    _ = pg_db

    def _make_temp_a() -> type[pgd.Table]:
        class SharedTemp(pgd.Table, temp=pgd.enums.OnCommit.DROP, schema="alpha_s"):
            first_col: Col[int]

        return SharedTemp

    def _make_temp_b() -> type[pgd.Table]:
        class SharedTemp(pgd.Table, temp=pgd.enums.OnCommit.DROP, schema="beta_s"):
            second_col: Col[str]

        return SharedTemp

    first_temp = _make_temp_a()
    second_temp = _make_temp_b()

    with pytest.raises(pgd.errors.SchemaLintError):
        pgd.Registry(first_temp, second_temp).freeze()
