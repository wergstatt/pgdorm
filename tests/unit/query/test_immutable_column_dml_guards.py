from typing import Any
from uuid import uuid4

import pytest

import pgdorm as pgd
from tests.test_support.external_fk_fixtures import ExternalOrder, OrderAuditMeta


def test_immutable_column_dml_guards_and_auto_skip() -> None:
    eo = ExternalOrder
    cols: tuple[Any, ...] = (
        eo.order_uuid,
        eo.region_id,
        eo.auth_user_id,
        eo.legacy_customer_id,
        eo.unique_auth_user_id,
        eo.uq_auth_user_id,
        eo.partial_auth_user_id,
        eo.created_code,
        eo.audit_meta,
        eo.notes,
    )
    order = eo(
        order_uuid=uuid4(),
        region_id=1,
        auth_user_id=10,
        legacy_customer_id=20,
        unique_auth_user_id=10,
        uq_auth_user_id=10,
        partial_auth_user_id=10,
        created_code="INIT",
        audit_meta=OrderAuditMeta(actor="alice", seq=1),
        notes="initial",
    )

    ins_sql = pgd.compile(pgd.insert(eo).values(order)).sql
    for tok in ("created_code", "order_uuid", "audit_meta"):
        assert tok in ins_sql
    assert "created_code" in pgd.compile(pgd.insert(eo).values([order])).sql
    ins_sel = pgd.insert(eo).from_select(pgd.select(eo).columns(*cols), columns=cols)
    assert "created_code" in pgd.compile(ins_sel).sql

    # Update.set rejects immutable columns (col, fk, logical_fk, self_fk, jsonb, public_id, pk)
    for col_name, bad_val in (
        ("created_code", "MUTATED"),
        ("region_id", 2),
        ("auth_user_id", 20),
        ("parent_external_order_id", 99),
        ("audit_meta", OrderAuditMeta(actor="bob", seq=2)),
        ("order_uuid", uuid4()),
        ("external_order_id", 5),
    ):
        pat = rf"Cannot UPDATE immutable column '{col_name}' in Update\.set on ExternalOrder"
        with pytest.raises(pgd.errors.QueryBuildError, match=pat):
            pgd.update(eo).set(**{col_name: bad_val})

    assert (
        "notes" in pgd.compile(pgd.update(eo).set(notes="u").where(eo.external_order_id == 1)).sql
    )

    m_base = pgd.merge(eo).using(eo).on(eo.order_uuid)
    for ctx, fn in (
        (
            "on_conflict_do_update on ExternalOrder",
            lambda: (
                pgd.insert(eo).values(order).on_conflict_do_update(eo.order_uuid, created_code="M")
            ),
        ),
        (
            r"Merge\.when_matched_update on ExternalOrder",
            lambda: m_base.when_matched_update(created_code=eo.created_code),
        ),
        (
            r"Merge\.when_not_matched_by_source_update",
            lambda: m_base.when_not_matched_by_source_update(created_code=pgd.lit("M")),
        ),
    ):
        with pytest.raises(
            pgd.errors.QueryBuildError,
            match=rf"Cannot UPDATE immutable column 'created_code' in {ctx}",
        ):
            fn()

    upsert_sql = pgd.compile(
        pgd.insert(eo).values(order).on_conflict_do_update(eo.order_uuid, by_name=True)
    ).sql
    set_cols = {
        ln.strip().split(" =", 1)[0]
        for ln in upsert_sql.split("DO UPDATE SET", 1)[1].splitlines()
        if " = " in ln
    }
    assert "notes" in set_cols
    for imm in (
        "created_code",
        "region_id",
        "auth_user_id",
        "parent_external_order_id",
        "audit_meta",
        "order_uuid",
        "server_uuid",
        "external_order_id",
    ):
        assert imm not in set_cols

    merge_sql = pgd.compile(
        m_base.when_matched_update(by_name=True).when_not_matched_insert(*(c.to(c) for c in cols))
    ).sql
    matched_part, insert_part = merge_sql.split("WHEN NOT MATCHED", 1)
    assert "notes = s.notes" in matched_part
    assert "created_code =" not in matched_part
    assert "audit_meta =" not in matched_part
    assert "created_code" in insert_part
    assert "audit_meta" in insert_part
