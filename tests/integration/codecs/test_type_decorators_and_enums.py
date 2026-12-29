"""Live PostgreSQL 19 tests for TypeDecorator arrays, list[IntEnum], and expression operands."""

from dataclasses import dataclass

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.model_fixtures import DecoratedArrayItem, LevelEnum, Money


async def test_type_decorator_arrays_enum_lists_and_all_operands_live(pg_db: TestDB) -> None:
    """`TypeDecorator` in lists, `list[IntEnum]`, and symmetric/variadic/case operands on PG 19."""

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _ItemDto:
        email: str
        price: Money
        parts: list[Money]
        levels: list[LevelEnum]

    await pg_db.create_all(DecoratedArrayItem)

    # 1. Write via insert(), insert_many(), copy_in(), and update() — read via all paths.
    ins_one = await pg_db.insert(
        DecoratedArrayItem(
            email=" ADA@x.org ",
            price=Money(cents=500),
            parts=[Money(cents=2), Money(cents=3)],
            levels=[LevelEnum.LOW, LevelEnum.HIGH],
        )
    )
    assert ins_one.email == "ada@x.org"
    assert ins_one.price == Money(cents=500)
    assert ins_one.parts == [Money(cents=2), Money(cents=3)]
    assert ins_one.levels == [LevelEnum.LOW, LevelEnum.HIGH]

    ins_many = await pg_db.all(
        pgd.insert(DecoratedArrayItem)
        .values(
            [
                DecoratedArrayItem(
                    email=" BOB@x.org ",
                    price=Money(cents=700),
                    parts=[Money(cents=7)],
                    levels=[LevelEnum.MED],
                )
            ],
        )
        .returning(DecoratedArrayItem)
    )
    assert ins_many[0].parts == [Money(cents=7)]
    assert ins_many[0].levels == [LevelEnum.MED]

    copied = await pg_db.copy_in(
        DecoratedArrayItem,
        [
            DecoratedArrayItem(
                email=" CARA@x.org ",
                price=Money(cents=900),
                parts=[Money(cents=4), Money(cents=5)],
                levels=[LevelEnum.HIGH, LevelEnum.MED],
            )
        ],
    )
    assert copied == 1

    upd = await pg_db.one(
        pgd.update(DecoratedArrayItem)
        .set(parts=[Money(cents=10), Money(cents=20)], levels=[LevelEnum.MED, LevelEnum.HIGH])
        .where(DecoratedArrayItem.email == " BOB@x.org ")
        .returning(DecoratedArrayItem)
    )
    assert upd.parts == [Money(cents=10), Money(cents=20)]
    assert upd.levels == [LevelEnum.MED, LevelEnum.HIGH]

    # Read via .all(), .columns(), .into(dataclass), and .stream()
    all_rows = await pg_db.all(
        pgd.select(DecoratedArrayItem).order_by(DecoratedArrayItem.decorated_array_item_id)
    )
    assert [r.parts for r in all_rows] == [
        [Money(cents=2), Money(cents=3)],
        [Money(cents=10), Money(cents=20)],
        [Money(cents=4), Money(cents=5)],
    ]
    assert [r.levels for r in all_rows] == [
        [LevelEnum.LOW, LevelEnum.HIGH],
        [LevelEnum.MED, LevelEnum.HIGH],
        [LevelEnum.HIGH, LevelEnum.MED],
    ]
    col_rows = await pg_db.all(
        pgd.select(DecoratedArrayItem)
        .columns(DecoratedArrayItem.parts, DecoratedArrayItem.levels)
        .where(DecoratedArrayItem.decorated_array_item_id == ins_one.decorated_array_item_id)
    )
    assert col_rows == [([Money(cents=2), Money(cents=3)], [LevelEnum.LOW, LevelEnum.HIGH])]
    dto = await pg_db.one(
        pgd.select(DecoratedArrayItem)
        .columns(
            DecoratedArrayItem.email,
            DecoratedArrayItem.price,
            DecoratedArrayItem.parts,
            DecoratedArrayItem.levels,
        )
        .where(DecoratedArrayItem.decorated_array_item_id == ins_one.decorated_array_item_id)
        .into(_ItemDto)
    )
    assert dto == _ItemDto(
        email="ada@x.org",
        price=Money(cents=500),
        parts=[Money(cents=2), Money(cents=3)],
        levels=[LevelEnum.LOW, LevelEnum.HIGH],
    )
    streamed = [
        row
        async for batch in pg_db.stream(
            pgd.select(DecoratedArrayItem).order_by(DecoratedArrayItem.decorated_array_item_id),
            batch_size=2,
        )
        for row in batch
    ]
    assert [r.parts for r in streamed] == [r.parts for r in all_rows]
    assert [r.levels for r in streamed] == [r.levels for r in all_rows]

    # 2. Symmetric comparisons, .op(), nullif(), coalesce(), case(), and array operators.
    eq_op = pgd.InfixOp("=", returns=bool)
    for pred in (
        DecoratedArrayItem.email == " ADA@x.org ",
        pgd.lit(" ADA@x.org ") == DecoratedArrayItem.email,
        DecoratedArrayItem.email == pgd.lit(" ADA@x.org "),
        DecoratedArrayItem.email.op(eq_op, " ADA@x.org "),
        pgd.lit(" ADA@x.org ").op(eq_op, DecoratedArrayItem.email),
        pgd.fn.nullif(DecoratedArrayItem.email, " ADA@x.org ").is_null(),
        ~DecoratedArrayItem.email.is_distinct_from(" ADA@x.org "),
        ~pgd.lit(" ADA@x.org ").is_distinct_from(DecoratedArrayItem.email),
        DecoratedArrayItem.price == Money(cents=500),
        pgd.lit(Money(cents=500)) == DecoratedArrayItem.price,
        DecoratedArrayItem.price.op(eq_op, Money(cents=500)),
        DecoratedArrayItem.parts.contains([Money(cents=2)]),
    ):
        found = await pg_db.all(pgd.select(DecoratedArrayItem).where(pred))
        assert [r.decorated_array_item_id for r in found] == [ins_one.decorated_array_item_id]

    coal_val = await pg_db.scalar(
        pgd.select(DecoratedArrayItem)
        .columns(pgd.fn.coalesce(DecoratedArrayItem.opt_email, " FALLBACK@x.org "))
        .where(DecoratedArrayItem.decorated_array_item_id == ins_one.decorated_array_item_id)
    )
    assert coal_val == "fallback@x.org"

    case_val = await pg_db.scalar(
        pgd.select(DecoratedArrayItem)
        .columns(
            pgd.case(
                (DecoratedArrayItem.opt_email.is_not_null(), DecoratedArrayItem.opt_email),
                else_=" ELSE_USER@x.org ",
            )
        )
        .where(DecoratedArrayItem.decorated_array_item_id == ins_one.decorated_array_item_id)
    )
    assert case_val == "else_user@x.org"

    appended = await pg_db.scalar(
        pgd.select(DecoratedArrayItem)
        .columns(DecoratedArrayItem.parts.array_append(Money(cents=99)))
        .where(DecoratedArrayItem.decorated_array_item_id == ins_one.decorated_array_item_id)
    )
    assert appended == [2, 3, 99]

    # Pattern / fragment operators intentionally skip the decorator (patterns != full values).
    like_rows = await pg_db.all(
        pgd.select(DecoratedArrayItem).where(DecoratedArrayItem.email.like("ada%"))
    )
    assert [r.decorated_array_item_id for r in like_rows] == [ins_one.decorated_array_item_id]
    sw_rows = await pg_db.all(
        pgd.select(DecoratedArrayItem).where(DecoratedArrayItem.email.startswith("ada"))
    )
    assert [r.decorated_array_item_id for r in sw_rows] == [ins_one.decorated_array_item_id]
