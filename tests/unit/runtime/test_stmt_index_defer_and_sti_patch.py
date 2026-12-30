"""Unit tests for single-statement stmt_index, TxOptions(defer=...), and STI root Patch."""

import importlib
from decimal import Decimal
from types import SimpleNamespace

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Booking, CardPayment, Payment, Region, Room

_cw = importlib.import_module("pgdorm.runtime._exec._compile_wire")
_dc = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
_opt = importlib.import_module("pgdorm.runtime._primitives._options")
_sc = importlib.import_module("pgdorm.runtime._primitives._shortcuts")
_ts = importlib.import_module("pgdorm.runtime._exec._tx_settings")
_wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")


def _fake_psy_err(sqlstate: str = "23505", message: str = "boom") -> object:
    diag = SimpleNamespace(
        sqlstate=sqlstate,
        message_primary=message,
        severity_nonlocalized="ERROR",
        severity="ERROR",
        message_detail=None,
        message_hint=None,
        statement_position=None,
        schema_name=None,
        table_name=None,
        column_name=None,
        datatype_name=None,
        constraint_name=None,
        source_function=None,
    )
    return SimpleNamespace(diag=diag)


def test_stmt_index_none_for_single_statements_and_zero_based_for_pipelines() -> None:
    user_stmt = _wt.WireStmt(sql="INSERT INTO x VALUES ($1)")
    user_stmt2 = _wt.WireStmt(sql="UPDATE x SET a = $1")
    prefix = (
        _cw.BEGIN_WIRE_STMT,
        *_cw.make_set_configs_stmt([("role", "clerk")]),
    )
    batch_single = [*prefix, user_stmt, _cw.COMMIT_WIRE_STMT]
    err_single = _dc.build_stmt_wire_error(
        batch_single,
        len(prefix),
        _fake_psy_err(),  # ty: ignore[invalid-argument-type]
        stmt_offset=0,
        report_stmt_index=False,
    )
    assert err_single.stmt_index is None

    # Pipeline batch ignores internal BEGIN/set_config prefix and indexes user ops 0, 1
    batch_pipe = [*prefix, user_stmt, user_stmt2, _cw.COMMIT_WIRE_STMT]
    err_p0 = _dc.build_stmt_wire_error(
        batch_pipe,
        len(prefix),
        _fake_psy_err(),  # ty: ignore[invalid-argument-type]
        stmt_offset=0,
        report_stmt_index=True,
    )
    err_p1 = _dc.build_stmt_wire_error(
        batch_pipe,
        len(prefix) + 1,
        _fake_psy_err(),  # ty: ignore[invalid-argument-type]
        stmt_offset=0,
        report_stmt_index=True,
    )
    assert err_p0.stmt_index == 0
    assert err_p1.stmt_index == 1


def test_tx_options_defer_resolves_fk_and_fuses_set_constraints_into_begin_prefix() -> None:
    opts = pgd.TxOptions(defer=(Region.parent_region_id,))
    names = _opt.resolve_deferred_fk_constraints(opts.defer)
    assert len(names) == 1
    assert "fk__region__parent_region_id" in names[0]

    # Preserved through prepare_scoped_tx_options
    scoped = _ts.prepare_scoped_tx_options((("app.x", "1"),), opts)
    assert scoped.defer == opts.defer

    from typing import Any

    # Fused into TxEnvelope.for_tx_options prefix as an internal statement
    fake_eng: Any = SimpleNamespace(pool_mode=pgd.enums.PoolMode.SESSION, search_path_sql=None)
    env = _cw.TxEnvelope.for_tx_options(fake_eng, opts)
    assert any(
        s.sql.startswith("SET CONSTRAINTS ") and s.sql.endswith(" DEFERRED") and s.internal
        for s in env.prefix
    )

    # Non-deferrable FK rejected eagerly
    with pytest.raises(pgd.errors.QueryBuildError, match="is not deferrable"):
        pgd.TxOptions(defer=(Room.dormitory_id,))

    # Non-FK column rejected eagerly
    with pytest.raises(pgd.errors.QueryBuildError, match="do not declare a foreign key"):
        pgd.TxOptions(defer=(Room.number,))


def test_update_accepts_root_patch_for_sti_variant_instance() -> None:
    card = CardPayment(
        payment_id=42,
        booking_id=7,
        amount=Decimal("10.00"),
        card_last4="9999",
    )
    patch = pgd.Patch(Payment, amount=Decimal("25.00"))
    plan = _sc.build_update_plan(card, patch)
    c = pgd.compile(plan.stmt)
    assert "UPDATE desk.payment" in c.sql
    assert 42 in c.params

    # Unrelated table mismatch still raises
    with pytest.raises(pgd.errors.QueryBuildError, match="table mismatch"):
        _sc.build_update_plan(card, pgd.Patch(Booking, reference_code="X"))
