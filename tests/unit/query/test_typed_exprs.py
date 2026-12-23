import subprocess
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import assert_type

import pytest

import pgdorm as pg
import pgdorm.typing as pgt
from tests.test_support.dorm import Guest, GuestReview, Region, StageGuestFeed

_REPO_ROOT = Path(__file__).resolve().parents[3]


def test_typed_expr_positive_inference() -> None:
    p_name = pg.param("name", str)
    p_any = pgt.UntypedParamRef(name="any_val")
    p_ids = pg.param("ids", list[int])
    assert_type(p_name, pgt.ParamRef[str])
    assert_type(p_any, pgt.UntypedParamRef)

    pred = (
        (Guest.first_name == "a")
        & (Guest.first_name == p_name)
        & (Guest.first_name == p_any)
        & (Guest.phone == Guest.first_name)
        & (Guest.guest_id.in_any([1, 2]))
        & (Guest.guest_id.in_any(p_ids))
        & (Guest.guest_id.in_any(p_any))
        & (GuestReview.score > Decimal("1.50"))
        & (pg.tuple_(GuestReview.title, GuestReview.score) > ("a", Decimal("1.00")))
    )
    assert_type(pred, pg.Expr[bool])

    total_expr = GuestReview.score + Decimal("1.00")
    assert_type(total_expr, pg.Expr[Decimal])
    qty_expr = Guest.peanut_points + 1
    assert_type(qty_expr, pg.Expr[int])
    lit_expr = pg.lit(42)
    assert_type(lit_expr, pg.Expr[int])
    pid_expr = pg.func("pg_backend_pid", returns=int)
    assert_type(pid_expr, pg.Expr[int])
    cast_expr = Guest.peanut_points.cast("text", returns=str)
    assert_type(cast_expr, pg.Expr[str])
    cast_expr2 = pg.cast(Guest.peanut_points, "text", returns=str)
    assert_type(cast_expr2, pg.Expr[str])
    cast_expr3 = pg.cast(1, "text", returns=str)
    assert_type(cast_expr3, pg.Expr[str])
    cast_expr4 = pg.cast(lit_expr, "text", returns=str)
    assert_type(cast_expr4, pg.Expr[str])
    first_alias = Guest.first_name.alias("first_name")
    assert_type(first_alias, pg.model.AliasedExpr[str])
    case_req = pg.case((Guest.peanut_points > 0, "ok"), else_="empty")
    assert_type(case_req, pg.Expr[str])
    case_opt = pg.case((Guest.peanut_points > 0, "ok"))
    assert_type(case_opt, pg.Expr[str | None])

    q_scalar = pg.select_expr(pid_expr)
    assert_type(q_scalar, pgt.Select[tuple[int]])
    q_agg = pg.select(GuestReview).columns(
        GuestReview.title, pg.count(), pg.sum(GuestReview.score), pg.min(GuestReview.guest_id)
    )
    assert_type(q_agg, pgt.Select[tuple[str, int, Decimal | None, int | None]])
    assert pg.compile(q_agg).sql.startswith("SELECT")
    assert pg.compile(pg.select_expr(cast_expr, cast_expr2, cast_expr3, cast_expr4)).sql
    assert pg.compile(pg.select_expr(case_req, case_opt, total_expr, qty_expr)).sql


def test_typed_expr_rejects_mismatches_in_ty(tmp_path: Path) -> None:
    bad = tmp_path / "bad_exprs.py"
    bad.write_text(
        "from decimal import Decimal\n"
        "import pgdorm as pg\n"
        "\n"
        "class BadItem(pg.Table):\n"
        "    bad_item_id: pg.Col[int] = pg.pk()\n"
        "    name: pg.Col[str] = pg.col()\n"
        "    price: pg.Col[Decimal] = pg.col()\n"
        "\n"
        "def bad() -> None:\n"
        "    _ = pg.select(BadItem).where(BadItem.name == 5)\n"
        "    _ = BadItem.bad_item_id > 'abc'\n"
        "    _ = BadItem.bad_item_id.in_any(['bad'])\n"
        "    _ = pg.select(BadItem).where(BadItem.name == pg.param('id', int))\n"
        "    _ = pg.select(BadItem).where(pg.lit(42))\n"
        "    _ = BadItem.price + 'abc'\n"
        "    _ = pg.tuple_(BadItem.name, BadItem.price) > (123, 'bad')\n"
        "    _ = pg.lit(1) & pg.lit(2)\n"
        "    _ = BadItem.name.to(123)\n"
        "    _ = BadItem.price.to(BadItem.name)\n",
        encoding="utf-8",
    )
    ty_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--extra-search-path",
            str(_REPO_ROOT / "python"),
            str(bad),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ty_proc.returncode != 0, ty_proc.stdout + ty_proc.stderr
    assert "Found 10 diagnostics" in (ty_proc.stdout + ty_proc.stderr), (
        ty_proc.stdout + ty_proc.stderr
    )


def test_typed_col_to_assignments_for_dml_and_merge() -> None:
    upd = (
        pg.update(Guest)
        .set(
            Guest.first_name.to("renamed"),
            Guest.peanut_points.to(Guest.peanut_points + 1),
            Guest.phone.to(pg.UNSET),
        )
        .where(Guest.guest_id == 1)
    )
    assert "first_name = $1,\n  peanut_points = peanut_points + $2" in pg.compile(upd).sql

    ins_one = (
        pg.insert(Guest)
        .values(Guest(email="a@dorm.pt", first_name="A", last_name="B", peanut_points=1))
        .on_conflict_do_update(
            Guest.email,
            assignments=[
                Guest.peanut_points.to(Guest.peanut_points + 1),
                Guest.phone.to(pg.UNSET),
            ],
        )
    )
    assert "ON CONFLICT" in pg.compile(ins_one).sql

    ins_many = pg.insert_many(
        Guest, [Guest(email="a@dorm.pt", first_name="A", last_name="B", peanut_points=1)]
    ).on_conflict_do_update(
        Guest.email,
        assignments=[Guest.first_name.to(pg.excluded(Guest.first_name))],
    )
    assert "EXCLUDED" in pg.compile(ins_many).sql

    mrg = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on((Guest.email, StageGuestFeed.email))
        .when_matched_update(
            Guest.first_name.to(StageGuestFeed.first_name),
            Guest.peanut_points.to(StageGuestFeed.peanut_points),
        )
        .when_not_matched_insert(
            Guest.email.to(StageGuestFeed.email),
            Guest.first_name.to(StageGuestFeed.first_name),
            Guest.last_name.to(StageGuestFeed.last_name),
            Guest.peanut_points.to(StageGuestFeed.peanut_points),
        )
    )
    assert "MERGE INTO" in pg.compile(mrg).sql

    mrg_by_name = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(by_name=True, exclude=(StageGuestFeed.peanut_points,))
        .when_not_matched_insert(
            Guest.first_name.to(StageGuestFeed.first_name),
            by_name=True,
            exclude=["peanut_points"],
        )
    )
    assert_type(mrg_by_name, pgt.Merge[Guest, StageGuestFeed])
    assert "MERGE INTO" in pg.compile(mrg_by_name).sql

    @dataclass(frozen=True, kw_only=True, slots=True)
    class GuestDto:
        email: str
        first_name: str
        last_name: str
        peanut_points: int = 1

    ins_dto = (
        pg.insert(Guest)
        .values(GuestDto(email="a@dorm.pt", first_name="A", last_name="B"), by_name=True, phone="1")
        .on_conflict_do_update(Guest.email, by_name=True, exclude=(Guest.peanut_points,))
    )
    assert_type(ins_dto, pgt.Insert[Guest])
    assert "ON CONFLICT" in pg.compile(ins_dto).sql

    ins_many_dto = pg.insert_many(
        Guest,
        [GuestDto(email="a@dorm.pt", first_name="A", last_name="B")],
        by_name=True,
    ).on_conflict_do_update(Guest.email, by_name=True)
    assert_type(ins_many_dto, pgt.InsertMany[Guest])
    assert "EXCLUDED" in pg.compile(ins_many_dto).sql

    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.update(Guest).set(Region.name.to("wrong"))  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            Region.name.to(StageGuestFeed.first_name)  # ty: ignore[invalid-argument-type]
        )
    mrg_expr = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(Guest.first_name.to("renamed"))
    )
    assert "first_name = $1" in pg.compile(mrg_expr).sql
    with pytest.raises(pg.QueryBuildError, match="requires a source column"):
        pg.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            Guest.first_name.to(pg.UNSET)
        )


def test_col_hash_and_expr_param_rhs() -> None:
    col_set = {Guest.first_name, Guest.peanut_points}
    assert Guest.first_name in col_set
    assert hash(Guest.peanut_points) == object.__hash__(Guest.peanut_points)

    # Typed param on Expr RHS compiles cleanly
    q = pg.select(Guest).where((Guest.peanut_points + 1) == pg.param("target", int))
    assert "$2" in pg.compile(q).sql

    # Untyped param on untyped Expr RHS raises TypeError
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        _ = pg.func("abs", Guest.peanut_points) == pgt.UntypedParamRef(name="target")
