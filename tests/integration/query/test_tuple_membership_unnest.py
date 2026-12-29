"""Unit and live-PG tests for constant-shape tuple_(...).in_any() and ne_all() via unnest()."""

import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import assert_type

import pytest

import pgdorm as pgd
from pgdorm.model import to_ddl_sql
from pgdorm.testing import TestDB, make_factory
from tests.test_support.dorm import Guest
from tests.test_support.ext_fixtures import ExtSchemaAccount
from tests.test_support.model_fixtures import DecoratedArrayItem, LevelEnum, Money


@pytest.mark.unit
def test_tuple_in_any_and_ne_all_constant_sql_shape_and_validation() -> None:
    tup = pgd.tuple_(Guest.guest_id, Guest.first_name)
    assert_type(tup, pgd.Expr[tuple[int, str]])

    c_empty = pgd.compile(pgd.select(Guest).where(tup.in_any([])))
    c_one = pgd.compile(pgd.select(Guest).where(tup.in_any([(1, "Ada")])))
    c_many = pgd.compile(pgd.select(Guest).where(tup.in_any([(i, f"g{i}") for i in range(1, 51)])))
    assert c_empty.sql == c_one.sql == c_many.sql
    assert c_empty.shape_hash == c_one.shape_hash == c_many.shape_hash
    assert "(guest_id, first_name) IN (SELECT * FROM unnest(" in c_empty.sql
    assert c_empty.param_types == ("BIGINT[]", "TEXT[]")
    assert c_empty.params == ([], [])
    assert c_one.params == ([1], ["Ada"])

    n_empty = pgd.compile(pgd.select(Guest).where(tup.ne_all([])))
    n_two = pgd.compile(pgd.select(Guest).where(tup.ne_all([(1, "Ada"), (2, "Grace")])))
    assert n_empty.sql == n_two.sql
    assert n_empty.shape_hash == n_two.shape_hash
    assert "NOT EXISTS (SELECT 1 FROM unnest(" in n_empty.sql

    # Inline DDL SQL renders ARRAY literals with explicit casts.
    assert "IN (SELECT * FROM unnest(ARRAY[1]::BIGINT[], ARRAY['Ada']::TEXT[]))" in to_ddl_sql(
        tup.in_any([(1, "Ada")]).node
    )

    # Validation errors on malformed inputs.
    with pytest.raises(pgd.errors.QueryBuildError, match=r"pgd\.unnest"):
        tup.in_any(pgd.param("pairs", list[str]))  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match=r"pgd\.unnest"):
        tup.in_any(pgd.lit(["x"]))  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="sequence of tuples"):
        tup.in_any("not-a-list")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="tuple elements"):
        tup.in_any([123])  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="arity mismatch"):
        tup.in_any([(1, "Ada", "extra")])  # ty: ignore[invalid-argument-type]


@pytest.mark.unit
def test_tuple_in_any_type_checker_rejects_wrong_arity_and_types(tmp_path: Path) -> None:
    snippet = tmp_path / "bad_tuple_in_any.py"
    snippet.write_text(
        "import pgdorm as pgd\n"
        "from tests.test_support.dorm import Guest\n"
        "t = pgd.tuple_(Guest.guest_id, Guest.first_name)\n"
        "t.in_any([(1,)])\n"
        "t.in_any([(1, 'Ada', 3)])\n"
        "t.in_any([('wrong', 123)])\n"
        "t.ne_all([('wrong', 123)])\n",
        encoding="utf-8",
    )
    ty_bin = Path(sys.executable).with_name("ty")
    if not ty_bin.exists():
        pytest.fail(f"Expected ty binary next to {sys.executable}")
    proc = subprocess.run(
        [str(ty_bin), "check", "--python", sys.executable, str(snippet)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert proc.stdout.count("invalid-argument-type") >= 4


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_tuple_in_any_and_ne_all_2col_3col_nulls_and_10k_rows(dorm_db: TestDB) -> None:
    # Seed rows including NULLs in birth_date (nullable column).
    seed_rows = [
        {"first_name": "Ada", "peanut_points": 10, "birth_date": date(2020, 1, 1)},
        {"first_name": "Ada", "peanut_points": 20, "birth_date": None},
        {"first_name": "Grace", "peanut_points": 10, "birth_date": date(2021, 5, 5)},
        {"first_name": "Linus", "peanut_points": 30, "birth_date": None},
        {"first_name": "Guido", "peanut_points": 40, "birth_date": date(2022, 9, 9)},
    ]
    created = await make_factory(Guest).create_many(dorm_db, seed_rows)
    all_rows = [(g.first_name, g.peanut_points, g.birth_date) for g in created]

    # 1. 2-column mixed types (str, int): empty list, single, multi
    tup2 = pgd.tuple_(Guest.first_name, Guest.peanut_points)
    for targets in (
        [],
        [("Ada", 10)],
        [("Ada", 10), ("Linus", 30), ("Nobody", 999)],
    ):
        got_in = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.first_name, Guest.peanut_points)
            .where(tup2.in_any(targets))
            .order_by(Guest.guest_id.asc())
        )
        exp_in = [(n, p) for n, p, _ in all_rows if (n, p) in targets]
        assert got_in == exp_in

        got_ne = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.first_name, Guest.peanut_points)
            .where(tup2.ne_all(targets))
            .order_by(Guest.guest_id.asc())
        )
        exp_ne = [(n, p) for n, p, _ in all_rows if (n, p) not in targets]
        assert got_ne == exp_ne

    # 2. 3-column mixed types (str, int, date | None) with NULLs in table AND in target list
    tup3 = pgd.tuple_(Guest.first_name, Guest.peanut_points, Guest.birth_date)
    targets3: list[tuple[str, int, date | None]] = [
        ("Ada", 10, date(2020, 1, 1)),
        ("Ghost", 99, None),
    ]
    got_in3 = await dorm_db.all(
        pgd.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points, Guest.birth_date)
        .where(tup3.in_any(targets3))
        .order_by(Guest.guest_id.asc())
    )
    assert got_in3 == [("Ada", 10, date(2020, 1, 1))]

    # ne_all uses NOT EXISTS so a NULL in targets3 or in table rows does NOT collapse results to [].
    got_ne3 = await dorm_db.all(
        pgd.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points, Guest.birth_date)
        .where(tup3.ne_all(targets3))
        .order_by(Guest.guest_id.asc())
    )
    exp_ne3 = [r for r in all_rows if r not in targets3]
    assert got_ne3 == exp_ne3

    # 3. 10,000 target tuples execute cleanly via Hash Semi/Anti Join with identical SQL shape
    big_targets: list[tuple[str, int]] = [
        ("Ada", 10),
        ("Guido", 40),
        *((f"synth_{i}", i) for i in range(9_998)),
    ]
    assert len(big_targets) == 10_000
    c_small = pgd.compile(pgd.select(Guest).where(tup2.in_any([("Ada", 10)])))
    c_big = pgd.compile(pgd.select(Guest).where(tup2.in_any(big_targets)))
    assert c_small.sql == c_big.sql

    got_big_in = await dorm_db.all(
        pgd.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points)
        .where(tup2.in_any(big_targets))
        .order_by(Guest.guest_id.asc())
    )
    assert got_big_in == [("Ada", 10), ("Guido", 40)]

    got_big_ne = await dorm_db.all(
        pgd.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points)
        .where(tup2.ne_all(big_targets))
        .order_by(Guest.guest_id.asc())
    )
    assert got_big_ne == [("Ada", 20), ("Grace", 10), ("Linus", 30)]


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_tuple_in_any_with_type_decorator_and_extension_schema(pg_db: TestDB) -> None:
    await pg_db.create_all(DecoratedArrayItem, ExtSchemaAccount)
    await pg_db.insert_many(
        [
            DecoratedArrayItem(
                email="Ada@Herd.ORG",
                price=Money(cents=500),
                parts=[Money(cents=100)],
                levels=[LevelEnum.LOW],
            ),
            DecoratedArrayItem(
                email="Grace@Herd.ORG",
                price=Money(cents=900),
                parts=[Money(cents=300)],
                levels=[LevelEnum.HIGH],
            ),
        ]
    )
    dtup = pgd.tuple_(DecoratedArrayItem.email, DecoratedArrayItem.price)
    found = await pg_db.all(
        pgd.select(DecoratedArrayItem)
        .columns(DecoratedArrayItem.email, DecoratedArrayItem.price)
        .where(dtup.in_any([("ADA@HERD.ORG", Money(cents=500))]))
    )
    assert found == [("ada@herd.org", Money(cents=500))]

    accs = await pg_db.insert_many(
        [
            ExtSchemaAccount(email="Ada@Example.COM", aliases=[]),
            ExtSchemaAccount(email="Bob@Example.COM", aliases=[]),
        ]
    )
    etup = pgd.tuple_(ExtSchemaAccount.ext_schema_account_id, ExtSchemaAccount.email)
    ci_in = await pg_db.all(
        pgd.select(ExtSchemaAccount)
        .columns(ExtSchemaAccount.email)
        .where(etup.in_any([(accs[0].ext_schema_account_id, "ada@example.com")]))
    )
    assert ci_in == [("Ada@Example.COM",)]
    ci_ne = await pg_db.all(
        pgd.select(ExtSchemaAccount)
        .columns(ExtSchemaAccount.email)
        .where(etup.ne_all([(accs[0].ext_schema_account_id, "ada@example.com")]))
    )
    assert ci_ne == [("Bob@Example.COM",)]
