from decimal import Decimal

import pytest
from pydantic import TypeAdapter

import pgdorm as pg
from pgdorm.runtime import ExecutedStmtInfo, Trace, WireFlushInfo
from tests.test_support.dorm import BankTransfer, CardPayment, Guest, Payment


class Credential(pg.Table, schema="public"):
    credential_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(unique=True)
    api_token: pg.Col[str] = pg.col(secret=True)
    note: pg.Col[str | None] = pg.col(default=None)


@pytest.mark.unit
def test_secret_column_redacts_table_create_and_patch_repr() -> None:
    assert Credential.api_token.secret is True
    assert Credential.email.secret is False
    aliased = Credential.alias("c")
    assert aliased.api_token.secret is True

    row = Credential(email="maya@dorm.pt", api_token="sk-live-super-secret")
    assert row.api_token == "sk-live-super-secret"
    assert "sk-live-super-secret" not in repr(row)
    assert "api_token='<redacted>'" in repr(row)
    assert "email='maya@dorm.pt'" in repr(row)

    create_dto = pg.Create(Credential, email="maya@dorm.pt", api_token="sk-create-secret")
    assert "sk-create-secret" not in repr(create_dto)
    assert "api_token='<redacted>'" in repr(create_dto)

    patch_dto = pg.Patch(Credential).set(Credential.api_token, "sk-patch-secret")
    assert "sk-patch-secret" not in repr(patch_dto)
    assert "api_token='<redacted>'" in repr(patch_dto)


@pytest.mark.unit
def test_secret_column_redacts_pydantic_json_serialization() -> None:
    row = Credential(email="maya@dorm.pt", api_token="sk-live-super-secret")
    adapter = TypeAdapter(Credential)
    dumped_json = adapter.dump_json(row)
    assert b"sk-live-super-secret" not in dumped_json

    # STI variant secret=True propagates onto root Payment and keeps NULL variant cols as None.
    assert BankTransfer.iban.secret is True
    assert Payment.__pg_columns__["iban"].secret is True
    pay_adapter = TypeAdapter(Payment)
    transfer = BankTransfer(booking_id=1, amount=Decimal("99.00"), iban="DE89370400440532013000")
    transfer_json = pay_adapter.dump_json(transfer)
    assert b"DE89370400440532013000" not in transfer_json
    assert b'"iban":"<redacted>"' in transfer_json

    card = CardPayment(booking_id=1, amount=Decimal("50.00"), card_last4="4242")
    card_dump = pay_adapter.dump_python(card)
    assert card_dump["iban"] is None
    assert card_dump["card_last4"] == "4242"


@pytest.mark.unit
def test_on_conflict_preserve_shorthand_compiles_excluded() -> None:
    g = Guest(email="maya@dorm.pt", first_name="Maya", last_name="Herd", phone="+351")
    q_single = pg.compile(
        pg.insert(Guest)
        .values(g)
        .on_conflict_do_update(Guest.email, preserve=(Guest.first_name, Guest.phone))
    )
    assert "ON CONFLICT (email) DO UPDATE SET" in q_single.sql
    assert "first_name = EXCLUDED.first_name" in q_single.sql
    assert "phone = EXCLUDED.phone" in q_single.sql

    q_many = pg.compile(
        pg.insert_many(Guest, [g]).on_conflict_do_update(Guest.email, preserve=(Guest.phone,))
    )
    assert "phone = EXCLUDED.phone" in q_many.sql

    p_ins = pg.prepare(
        lambda email, first: (
            pg.insert(Guest)
            .values(Guest(email=email, first_name=first, last_name="Herd"))
            .returning(Guest)
        )
    )
    assert p_ins.param_names == ("email", "first")
    assert "INSERT INTO desk.guest" in p_ins.sql
    bound = p_ins.bind(email="a@b.c", first="Maya")
    assert "INSERT INTO desk.guest" in pg.compile(bound).sql


@pytest.mark.unit
def test_trace_n_plus_1_detection_unit() -> None:
    def _make_flush(stmts: tuple[ExecutedStmtInfo, ...]) -> WireFlushInfo:
        return WireFlushInfo(
            wave_index=0,
            statements=stmts,
            sync_count=1,
            bytes_sent=64,
            bytes_recv=64,
            wall_us=100,
        )

    st_a = ExecutedStmtInfo(
        sql="SELECT x FROM public.t WHERE id = $1",
        op_tag="orders.load_one",
        shape_hash=111,
        prepared_hit=True,
        rows=1,
        rows_affected=1,
    )
    st_b = ExecutedStmtInfo(
        sql="SELECT y FROM u",
        op_tag=None,
        shape_hash=222,
        prepared_hit=True,
        rows=1,
        rows_affected=1,
    )
    st_ctrl = ExecutedStmtInfo(
        sql="BEGIN",
        op_tag=None,
        shape_hash=0,
        prepared_hit=False,
        rows=0,
        rows_affected=0,
    )

    tr = Trace.__new__(Trace)
    tr._events = [
        _make_flush((st_a,)),
        _make_flush((st_a,)),
        _make_flush((st_a,)),
        _make_flush((st_b,)),
        _make_flush((st_b,)),
        _make_flush((st_ctrl,)),
        _make_flush((st_a, st_b)),
    ]
    with pytest.raises(ValueError, match="threshold must be >= 2"):
        tr.n_plus_1_patterns(threshold=1)

    found = tr.n_plus_1_patterns(threshold=3)
    assert len(found) == 1
    assert found[0].count == 3
    assert found[0].shape_hash == 111
    assert found[0].op_tag == "orders.load_one"

    with pytest.raises(AssertionError, match=r"3x orders\.load_one"):
        tr.assert_no_n_plus_1(threshold=3)

    clean = Trace.__new__(Trace)
    clean._events = [_make_flush((st_a,)), _make_flush((st_b,)), _make_flush((st_a, st_b))]
    assert clean.n_plus_1_patterns(threshold=3) == []
    clean.assert_no_n_plus_1(threshold=3)
