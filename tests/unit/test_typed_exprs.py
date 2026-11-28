import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import assert_type

import pytest

import pgdorm as pg
import pgdorm.typing as pgt

_REPO_ROOT = Path(__file__).resolve().parents[2]


class _Widget(pg.Table, name="typed_widget"):
    typed_widget_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()
    note: pg.Col[str | None] = pg.col(default=None)
    price: pg.Col[Decimal] = pg.col()
    qty: pg.Col[int] = pg.col(default=0)


def test_typed_expr_positive_inference() -> None:
    p_name = pg.param("name", str)
    p_any = pg.param("any_val")
    p_ids = pg.param("ids", list[int])
    assert_type(p_name, pgt.ParamRef[str])
    assert_type(p_any, pgt.UntypedParamRef)

    pred = (
        (_Widget.name == "a")
        & (_Widget.name == p_name)
        & (_Widget.name == p_any)
        & (_Widget.note == _Widget.name)
        & (_Widget.typed_widget_id.in_any([1, 2]))
        & (_Widget.typed_widget_id.in_any(p_ids))
        & (_Widget.typed_widget_id.in_any(p_any))
        & (_Widget.price > Decimal("1.50"))
        & (pg.tuple_(_Widget.name, _Widget.price) > ("a", Decimal("1.00")))
    )
    assert_type(pred, pg.Expr[bool])

    total_expr = _Widget.price + Decimal("1.00")
    assert_type(total_expr, pg.Expr[Decimal])
    qty_expr = _Widget.qty + 1
    assert_type(qty_expr, pg.Expr[int])
    lit_expr = pg.lit(42)
    assert_type(lit_expr, pg.Expr[int])
    pid_expr = pg.func("pg_backend_pid", returns=int)
    assert_type(pid_expr, pg.Expr[int])
    cast_expr = _Widget.qty.cast("text", returns=str)
    assert_type(cast_expr, pg.Expr[str])
    cast_expr2 = pg.cast(_Widget.qty, "text", returns=str)
    assert_type(cast_expr2, pg.Expr[str])
    cast_expr3 = pg.cast(1, "text", returns=str)
    assert_type(cast_expr3, pg.Expr[str])
    cast_expr4 = pg.cast(lit_expr, "text", returns=str)
    assert_type(cast_expr4, pg.Expr[str])
    cref = pg.col_ref("name", returns=str)
    assert_type(cref, pg.Expr[str])
    case_req = pg.case((_Widget.qty > 0, "ok"), else_="empty")
    assert_type(case_req, pg.Expr[str])
    case_opt = pg.case((_Widget.qty > 0, "ok"))
    assert_type(case_opt, pg.Expr[str | None])

    q_scalar = pg.select_expr(pid_expr)
    assert_type(q_scalar, pg.Select[tuple[int]])
    q_agg = pg.select(_Widget).columns(
        _Widget.name, pg.count(), pg.sum(_Widget.price), pg.min(_Widget.qty)
    )
    assert_type(q_agg, pg.Select[tuple[str, int, Decimal | None, int | None]])
    assert pg.compile(q_agg).sql.startswith("SELECT")
    assert pg.compile(pg.select_expr(cast_expr, cast_expr2, cast_expr3, cast_expr4, cref)).sql
    assert pg.compile(pg.select_expr(case_req, case_opt, total_expr, qty_expr)).sql


def test_typed_expr_rejects_mismatches_in_mypy_and_ty(tmp_path: Path) -> None:
    bad = tmp_path / "bad_exprs.py"
    bad.write_text(
        "\n".join(
            [
                "from decimal import Decimal",
                "import pgdorm as pg",
                "",
                "class Item(pg.Table, name='bad_item'):",
                "    bad_item_id: pg.Col[int] = pg.pk(default=pg.identity())",
                "    name: pg.Col[str] = pg.col()",
                "    price: pg.Col[Decimal] = pg.col()",
                "",
                "def bad() -> None:",
                "    _ = pg.select(Item).where(Item.name == 5)",
                "    _ = Item.bad_item_id > 'abc'",
                "    _ = Item.bad_item_id.in_any(['bad'])",
                "    _ = pg.select(Item).where(Item.name == pg.param('id', int))",
                "    _ = pg.select(Item).where(pg.lit(42))",
                "    _ = Item.price + 1",
                "    _ = pg.tuple_(Item.name, Item.price) > (123, 'bad')",
                "    _ = pg.lit(1) & pg.lit(2)",
                "    _ = Item.name.to(123)",
                "    _ = Item.price.to(Item.name)",
            ]
        ),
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

    mypy_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--no-incremental",
            "--cache-dir=/dev/null",
            str(bad),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    mypy_out = mypy_proc.stdout + mypy_proc.stderr
    assert mypy_proc.returncode != 0, mypy_out
    for line_no in range(10, 20):
        assert f":{line_no}: error:" in mypy_out, (
            f"Expected mypy error on line {line_no}:\n{mypy_out}"
        )


def test_typed_col_to_assignments_for_dml_and_merge() -> None:
    class _Other(pg.Table, name="typed_other"):
        typed_other_id: pg.Col[int] = pg.pk(default=pg.identity())
        name: pg.Col[str] = pg.col()

    class _Stage(pg.Table, name="typed_widget_stage", temp=True):
        name: pg.Col[str] = pg.col()
        price: pg.Col[Decimal] = pg.col()
        qty: pg.Col[int] = pg.col()

    upd = (
        pg.update(_Widget)
        .set(
            _Widget.name.to("renamed"),
            _Widget.qty.to(_Widget.qty + 1),
            _Widget.note.to(pg.UNSET),
        )
        .where(_Widget.typed_widget_id == 1)
    )
    assert '"name" = $1,\n  "qty" = "qty" + $2' in pg.compile(upd).sql

    ins_one = (
        pg.insert(_Widget)
        .values(_Widget(name="a", price=Decimal("1.00"), qty=1))
        .on_conflict_do_update(
            _Widget.name,
            assignments=[_Widget.qty.to(_Widget.qty + 1), _Widget.note.to(pg.UNSET)],
        )
    )
    assert "ON CONFLICT" in pg.compile(ins_one).sql

    ins_many = pg.insert_many(
        _Widget, [_Widget(name="a", price=Decimal("1.00"), qty=1)]
    ).on_conflict_do_update(
        _Widget.name,
        assignments=[_Widget.price.to(pg.excluded(_Widget.price))],
    )
    assert "EXCLUDED" in pg.compile(ins_many).sql

    mrg = (
        pg.merge(_Widget)
        .using(_Stage)
        .on((_Widget.name, _Stage.name))
        .when_matched_update(_Widget.price.to(_Stage.price), _Widget.qty.to(_Stage.qty))
        .when_not_matched_insert(
            _Widget.name.to(_Stage.name),
            _Widget.price.to(_Stage.price),
            _Widget.qty.to(_Stage.qty),
        )
    )
    assert "MERGE INTO" in pg.compile(mrg).sql

    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.update(_Widget).set(_Other.name.to("wrong"))
    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.merge(_Widget).using(_Stage).on(_Widget.name).when_matched_update(
            _Other.name.to(_Stage.name)
        )
    with pytest.raises(pg.QueryBuildError, match="requires a source column"):
        pg.merge(_Widget).using(_Stage).on(_Widget.name).when_matched_update(
            _Widget.price.to(Decimal("1.00"))
        )


def test_col_hash_and_expr_param_rhs() -> None:
    col_set = {_Widget.name, _Widget.qty}
    assert _Widget.name in col_set
    assert hash(_Widget.qty) == object.__hash__(_Widget.qty)

    # Typed param on Expr RHS compiles cleanly
    q = pg.select(_Widget).where((_Widget.qty + 1) == pg.param("target", int))
    assert "$2" in pg.compile(q).sql

    # Untyped param on untyped Expr RHS raises TypeError
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        _ = pg.func("abs", _Widget.qty) == pg.param("target")
