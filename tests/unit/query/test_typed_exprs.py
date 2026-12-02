import subprocess
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import assert_type

import pytest

import pgdorm as pg
import pgdorm.typing as pgt

_REPO_ROOT = Path(__file__).resolve().parents[3]


class TypedWidget(pg.Table):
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
        (TypedWidget.name == "a")
        & (TypedWidget.name == p_name)
        & (TypedWidget.name == p_any)
        & (TypedWidget.note == TypedWidget.name)
        & (TypedWidget.typed_widget_id.in_any([1, 2]))
        & (TypedWidget.typed_widget_id.in_any(p_ids))
        & (TypedWidget.typed_widget_id.in_any(p_any))
        & (TypedWidget.price > Decimal("1.50"))
        & (pg.tuple_(TypedWidget.name, TypedWidget.price) > ("a", Decimal("1.00")))
    )
    assert_type(pred, pg.Expr[bool])

    total_expr = TypedWidget.price + Decimal("1.00")
    assert_type(total_expr, pg.Expr[Decimal])
    qty_expr = TypedWidget.qty + 1
    assert_type(qty_expr, pg.Expr[int])
    lit_expr = pg.lit(42)
    assert_type(lit_expr, pg.Expr[int])
    pid_expr = pg.func("pg_backend_pid", returns=int)
    assert_type(pid_expr, pg.Expr[int])
    cast_expr = TypedWidget.qty.cast("text", returns=str)
    assert_type(cast_expr, pg.Expr[str])
    cast_expr2 = pg.cast(TypedWidget.qty, "text", returns=str)
    assert_type(cast_expr2, pg.Expr[str])
    cast_expr3 = pg.cast(1, "text", returns=str)
    assert_type(cast_expr3, pg.Expr[str])
    cast_expr4 = pg.cast(lit_expr, "text", returns=str)
    assert_type(cast_expr4, pg.Expr[str])
    cref = pg.col_ref("name", returns=str)
    assert_type(cref, pg.Expr[str])
    case_req = pg.case((TypedWidget.qty > 0, "ok"), else_="empty")
    assert_type(case_req, pg.Expr[str])
    case_opt = pg.case((TypedWidget.qty > 0, "ok"))
    assert_type(case_opt, pg.Expr[str | None])

    q_scalar = pg.select_expr(pid_expr)
    assert_type(q_scalar, pg.Select[tuple[int]])
    q_agg = pg.select(TypedWidget).columns(
        TypedWidget.name, pg.count(), pg.sum(TypedWidget.price), pg.min(TypedWidget.qty)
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
                "class BadItem(pg.Table):",
                "    bad_item_id: pg.Col[int] = pg.pk(default=pg.identity())",
                "    name: pg.Col[str] = pg.col()",
                "    price: pg.Col[Decimal] = pg.col()",
                "",
                "def bad() -> None:",
                "    _ = pg.select(BadItem).where(BadItem.name == 5)",
                "    _ = BadItem.bad_item_id > 'abc'",
                "    _ = BadItem.bad_item_id.in_any(['bad'])",
                "    _ = pg.select(BadItem).where(BadItem.name == pg.param('id', int))",
                "    _ = pg.select(BadItem).where(pg.lit(42))",
                "    _ = BadItem.price + 'abc'",
                "    _ = pg.tuple_(BadItem.name, BadItem.price) > (123, 'bad')",
                "    _ = pg.lit(1) & pg.lit(2)",
                "    _ = BadItem.name.to(123)",
                "    _ = BadItem.price.to(BadItem.name)",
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
    class TypedOther(pg.Table):
        typed_other_id: pg.Col[int] = pg.pk(default=pg.identity())
        name: pg.Col[str] = pg.col()

    class TypedWidgetStage(pg.Table, temp=True):
        name: pg.Col[str] = pg.col()
        price: pg.Col[Decimal] = pg.col()
        qty: pg.Col[int] = pg.col()

    upd = (
        pg.update(TypedWidget)
        .set(
            TypedWidget.name.to("renamed"),
            TypedWidget.qty.to(TypedWidget.qty + 1),
            TypedWidget.note.to(pg.UNSET),
        )
        .where(TypedWidget.typed_widget_id == 1)
    )
    assert '"name" = $1,\n  "qty" = "qty" + $2' in pg.compile(upd).sql

    ins_one = (
        pg.insert(TypedWidget)
        .values(TypedWidget(name="a", price=Decimal("1.00"), qty=1))
        .on_conflict_do_update(
            TypedWidget.name,
            assignments=[TypedWidget.qty.to(TypedWidget.qty + 1), TypedWidget.note.to(pg.UNSET)],
        )
    )
    assert "ON CONFLICT" in pg.compile(ins_one).sql

    ins_many = pg.insert_many(
        TypedWidget, [TypedWidget(name="a", price=Decimal("1.00"), qty=1)]
    ).on_conflict_do_update(
        TypedWidget.name,
        assignments=[TypedWidget.price.to(pg.excluded(TypedWidget.price))],
    )
    assert "EXCLUDED" in pg.compile(ins_many).sql

    mrg = (
        pg.merge(TypedWidget)
        .using(TypedWidgetStage)
        .on((TypedWidget.name, TypedWidgetStage.name))
        .when_matched_update(
            TypedWidget.price.to(TypedWidgetStage.price),
            TypedWidget.qty.to(TypedWidgetStage.qty),
        )
        .when_not_matched_insert(
            TypedWidget.name.to(TypedWidgetStage.name),
            TypedWidget.price.to(TypedWidgetStage.price),
            TypedWidget.qty.to(TypedWidgetStage.qty),
        )
    )
    assert "MERGE INTO" in pg.compile(mrg).sql

    mrg_by_name = (
        pg.merge(TypedWidget)
        .using(TypedWidgetStage)
        .on(TypedWidget.name)
        .when_matched_update(by_name=True, exclude=(TypedWidgetStage.qty,))
        .when_not_matched_insert(
            TypedWidget.price.to(TypedWidgetStage.price),
            by_name=True,
            exclude=["qty"],
        )
    )
    assert_type(mrg_by_name, pg.Merge[TypedWidget, TypedWidgetStage])
    assert "MERGE INTO" in pg.compile(mrg_by_name).sql

    @dataclass(frozen=True, kw_only=True, slots=True)
    class TypedWidgetDto:
        name: str
        price: Decimal
        qty: int = 1

    ins_dto = (
        pg.insert(TypedWidget)
        .values(TypedWidgetDto(name="a", price=Decimal("1.00")), by_name=True, note="hi")
        .on_conflict_do_update(TypedWidget.name, by_name=True, exclude=(TypedWidget.qty,))
    )
    assert_type(ins_dto, pg.Insert[TypedWidget])
    assert "ON CONFLICT" in pg.compile(ins_dto).sql

    ins_many_dto = pg.insert_many(
        TypedWidget,
        [TypedWidgetDto(name="a", price=Decimal("1.00"))],
        by_name=True,
    ).on_conflict_do_update(TypedWidget.name, by_name=True)
    assert_type(ins_many_dto, pg.InsertMany[TypedWidget])
    assert "EXCLUDED" in pg.compile(ins_many_dto).sql

    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.update(TypedWidget).set(TypedOther.name.to("wrong"))
    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.merge(TypedWidget).using(TypedWidgetStage).on(TypedWidget.name).when_matched_update(
            TypedOther.name.to(TypedWidgetStage.name)
        )
    with pytest.raises(pg.QueryBuildError, match="requires a source column"):
        pg.merge(TypedWidget).using(TypedWidgetStage).on(TypedWidget.name).when_matched_update(
            TypedWidget.price.to(Decimal("1.00"))
        )


def test_col_hash_and_expr_param_rhs() -> None:
    col_set = {TypedWidget.name, TypedWidget.qty}
    assert TypedWidget.name in col_set
    assert hash(TypedWidget.qty) == object.__hash__(TypedWidget.qty)

    # Typed param on Expr RHS compiles cleanly
    q = pg.select(TypedWidget).where((TypedWidget.qty + 1) == pg.param("target", int))
    assert "$2" in pg.compile(q).sql

    # Untyped param on untyped Expr RHS raises TypeError
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        _ = pg.func("abs", TypedWidget.qty) == pg.param("target")
