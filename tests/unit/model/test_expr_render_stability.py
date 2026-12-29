"""Golden expression SQL rendering stability and offline migration compatibility tests."""

from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.model import to_ddl_sql
from tests.test_support.dorm import Charge, Guest
from tests.test_support.model_fixtures import InlineGeneratedItem


@pytest.mark.unit
def test_canonical_expression_ddl_and_dml_text_stability() -> None:
    """Pin canonical SQL text for arithmetic, comparison, concat, and mixed-precedence chains.

    IMPORTANT: Changing any rendered expression text asserted below causes offline migration
    drift (table rewrites / constraint churn) for all users with existing migration files.
    """
    a, b, c = Charge.quantity, Charge.unit_price, Charge.charge_id
    # Left-associative arithmetic stays flat without redundant parentheses.
    assert to_ddl_sql((a + b - c).node) == "quantity + unit_price - charge_id"
    assert to_ddl_sql((a - b + c).node) == "quantity - unit_price + charge_id"
    assert to_ddl_sql((a - b - c).node) == "quantity - unit_price - charge_id"
    assert to_ddl_sql((a * b * c).node) == "quantity * unit_price * charge_id"
    assert to_ddl_sql((a + b - c >= 0).node) == "quantity + unit_price - charge_id >= 0"
    assert to_ddl_sql((a - b + c > 5).node) == "quantity - unit_price + charge_id > 5"

    # Right-nested same-precedence operations keep mandatory parentheses.
    assert to_ddl_sql((a - (b - c)).node) == "quantity - (unit_price - charge_id)"
    assert to_ddl_sql((a - (b + c)).node) == "quantity - (unit_price + charge_id)"
    assert to_ddl_sql((a + (b - c)).node) == "quantity + (unit_price - charge_id)"
    assert to_ddl_sql(((a + b) * c).node) == "(quantity + unit_price) * charge_id"

    # Left-associative string/other operators stay flat on the left and parenthesize on the right.
    assert (
        to_ddl_sql(Guest.first_name.concat(Guest.last_name).concat(Guest.email).node)
        == "first_name || last_name || email"
    )
    assert (
        to_ddl_sql(Guest.email.regex(Guest.first_name.concat(Guest.last_name)).node)
        == "email ~ (first_name || last_name)"
    )

    # DML shares the exact same left-associative parenthesization rules.
    q = pgd.compile(
        pgd.select(Charge).columns(
            (a + b - c).alias("net"),
            (a - (b - c)).alias("rhs_paren"),
        )
    )
    assert "quantity + unit_price - charge_id AS net" in q.sql
    assert "quantity - (unit_price - charge_id) AS rhs_paren" in q.sql


@pytest.mark.unit
def test_offline_plan_empty_against_unparenthesized_left_assoc_migration(tmp_path: Path) -> None:
    """An existing migration with flat left-associative DDL expressions produces an empty plan."""
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    app = pgdm.MigrationApp(
        pgd.Registry(InlineGeneratedItem),
        schema="ext",
        migrations_dir=mig_dir,
    )
    initial_plan = app.plan_offline(title="initial", from_empty=True)
    rendered = pgdm.render_python_migration(initial_plan)
    assert "qty * unit_cents" in rendered
    (mig_dir / f"{initial_plan.slug}.py").write_text(rendered, encoding="utf-8")

    # Replaying the recorded flat DDL produces zero offline migration operations.
    followup_plan = app.plan_offline(title="noop_check")
    assert followup_plan.ops == ()

    # Replaying a pre-existing migration with flat left-associative generated/check/index text
    # matches current renderer output identically (no spurious parentheses added).
    assert to_ddl_sql((Charge.quantity + Charge.unit_price - Charge.charge_id).node) == (
        "quantity + unit_price - charge_id"
    )
    assert to_ddl_sql((Charge.quantity + Charge.unit_price - Charge.charge_id >= 0).node) == (
        "quantity + unit_price - charge_id >= 0"
    )
    assert to_ddl_sql((Charge.quantity - Charge.unit_price + Charge.charge_id > 5).node) == (
        "quantity - unit_price + charge_id > 5"
    )


@pytest.mark.unit
def test_expr_helper_edge_branches_full_coverage() -> None:
    """Cover edge branches of OrderSpec, Expr.cast, sibling metadata, array binders, and tuples."""
    import importlib

    from pgdorm.model import SlotBinder
    from tests.test_support.ext_fixtures import CITEXT_CUSTOM_SCHEMA_EXT, ExtSchemaAccount
    from tests.test_support.model_fixtures import DecoratedArrayItem

    expr_ops = importlib.import_module("pgdorm.model._expr._expr_ops")

    # 1. OrderSpec.__eq__ returns NotImplemented for non-OrderSpec
    spec = Guest.guest_id.asc()
    assert (spec == "not_an_order_spec") is False

    # 2. Expr.cast(..., CustomType(..., extension=...)) propagates ext_schema
    casted = Guest.email.cast(
        pgd.types.CustomType("citext", extension=CITEXT_CUSTOM_SCHEMA_EXT), returns=str
    )
    assert "OPERATOR(ext_tools.=)" in pgd.compile(pgd.select(Guest).where(casted == "a")).sql

    # 3. Sibling source/ext_schema inference with NamedExpr and multiple typed siblings
    cte = pgd.cte("c_dec", pgd.select(DecoratedArrayItem).columns(DecoratedArrayItem.email))
    co_cte = pgd.fn.coalesce(cte[DecoratedArrayItem.email], "FALLBACK@HERD.ORG")
    assert co_cte._source_col is DecoratedArrayItem.email
    co_two = pgd.fn.coalesce(ExtSchemaAccount.email, ExtSchemaAccount.email)
    assert co_two._expr_ext_schema() == "ext_tools"
    co_two_dec = pgd.fn.coalesce(DecoratedArrayItem.email, DecoratedArrayItem.email)
    assert co_two_dec._source_col is DecoratedArrayItem.email

    # 4. unwrap_array_elem_binder elementwise=True and plain non-array fallback
    def _lower(v: object) -> object:
        return str(v).lower()

    elem_b = expr_ops.unwrap_array_elem_binder(SlotBinder(fn=_lower, elementwise=True))
    assert elem_b is not None
    assert not elem_b.elementwise
    assert elem_b.bind("HI") == "hi"
    assert expr_ops.unwrap_array_elem_binder(SlotBinder(fn=_lower, elementwise=False)) is None

    # 5. _infer_tuple_col_pg_type with untyped func expression (inferred from value & empty->text)
    untyped_fn = pgd.func("lower", Guest.first_name)
    c_inf = pgd.compile(
        pgd.select(Guest).where(pgd.tuple_(untyped_fn, Guest.guest_id).in_any([("ada", 1)]))
    )
    assert c_inf.param_types == ("TEXT[]", "BIGINT[]")
    c_emp = pgd.compile(pgd.select(Guest).where(pgd.tuple_(untyped_fn, Guest.guest_id).in_any([])))
    assert c_emp.param_types == ("TEXT[]", "BIGINT[]")
    c_null_only = pgd.compile(
        pgd.select(Guest).where(pgd.tuple_(untyped_fn, Guest.guest_id).in_any([(None, 1)]))
    )
    assert c_null_only.param_types == ("TEXT[]", "BIGINT[]")
