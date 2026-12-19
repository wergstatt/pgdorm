from dataclasses import dataclass
from typing import ClassVar
from uuid import uuid4

import pytest

import pgdorm as pg
from tests.test_support.dorm import (
    Species,
)
from tests.test_support.external_fk_fixtures import ExternalOrder, OrderAuditMeta


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestDto:
    email: str
    first_name: str
    last_name: str
    peanut_points: int = 1


@dataclass(frozen=True, kw_only=True, slots=True)
class StageGuestDto:
    email: str
    first_name: str
    last_name: str
    species_type_id: Species = Species.SAVANNA


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtraGuestDto:
    email: str
    first_name: str
    last_name: str
    species_type_id: Species = Species.SAVANNA
    scratch: str


@dataclass(frozen=True, kw_only=True, slots=True)
class KeyOnlyDto:
    email: str


class DuckBaseModel:
    model_fields: ClassVar[dict[str, object]] = {
        "email": object(),
        "first_name": object(),
        "last_name": object(),
    }

    def __init__(self, *, email: str, first_name: str, last_name: str) -> None:
        self.email = email
        self.first_name = first_name
        self.last_name = last_name


def test_immutable_column_dml_guards_and_auto_skip() -> None:
    uid = uuid4()
    order = ExternalOrder(
        order_uuid=uid,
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

    # Insert, InsertMany, InsertFromSelect allow immutable columns
    ins_sql = pg.compile(pg.insert(ExternalOrder).values(order)).sql
    assert "created_code" in ins_sql
    assert "order_uuid" in ins_sql
    assert "audit_meta" in ins_sql

    ins_many_sql = pg.compile(pg.insert_many(ExternalOrder, [order])).sql
    assert "created_code" in ins_many_sql

    ins_sel_sql = pg.compile(
        pg.insert(ExternalOrder).from_select(
            pg.select(ExternalOrder).columns(
                ExternalOrder.order_uuid,
                ExternalOrder.region_id,
                ExternalOrder.auth_user_id,
                ExternalOrder.legacy_customer_id,
                ExternalOrder.unique_auth_user_id,
                ExternalOrder.uq_auth_user_id,
                ExternalOrder.partial_auth_user_id,
                ExternalOrder.created_code,
                ExternalOrder.audit_meta,
                ExternalOrder.notes,
            ),
            columns=(
                ExternalOrder.order_uuid,
                ExternalOrder.region_id,
                ExternalOrder.auth_user_id,
                ExternalOrder.legacy_customer_id,
                ExternalOrder.unique_auth_user_id,
                ExternalOrder.uq_auth_user_id,
                ExternalOrder.partial_auth_user_id,
                ExternalOrder.created_code,
                ExternalOrder.audit_meta,
                ExternalOrder.notes,
            ),
        )
    ).sql
    assert "created_code" in ins_sel_sql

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
        with pytest.raises(
            pg.QueryBuildError,
            match=rf"Cannot UPDATE immutable column '{col_name}' in Update\.set on ExternalOrder",
        ):
            pg.update(ExternalOrder).set(**{col_name: bad_val})

    # Mutable column updates succeed
    assert (
        "notes"
        in pg.compile(
            pg.update(ExternalOrder)
            .set(notes="updated")
            .where(ExternalOrder.external_order_id == 1)
        ).sql
    )

    # on_conflict_do_update rejects explicit immutable column
    with pytest.raises(
        pg.QueryBuildError,
        match=(
            r"Cannot UPDATE immutable column 'created_code' "
            r"in on_conflict_do_update on ExternalOrder"
        ),
    ):
        pg.insert(ExternalOrder).values(order).on_conflict_do_update(
            ExternalOrder.order_uuid, created_code="MUTATED"
        )

    # on_conflict_do_update(by_name=True) auto-skips immutable columns
    upsert_sql = pg.compile(
        pg.insert(ExternalOrder)
        .values(order)
        .on_conflict_do_update(ExternalOrder.order_uuid, by_name=True)
    ).sql
    set_clause = upsert_sql.split("DO UPDATE SET", 1)[1]
    set_cols = {line.strip().split(" =", 1)[0] for line in set_clause.splitlines() if " = " in line}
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

    # Merge.when_matched_update / when_not_matched_by_source_update reject immutable columns
    with pytest.raises(
        pg.QueryBuildError,
        match=(
            r"Cannot UPDATE immutable column 'created_code' "
            r"in Merge\.when_matched_update on ExternalOrder"
        ),
    ):
        pg.merge(ExternalOrder).using(ExternalOrder).on(
            ExternalOrder.order_uuid
        ).when_matched_update(created_code=ExternalOrder.created_code)

    with pytest.raises(
        pg.QueryBuildError,
        match=(
            r"Cannot UPDATE immutable column 'created_code' "
            r"in Merge\.when_not_matched_by_source_update"
        ),
    ):
        pg.merge(ExternalOrder).using(ExternalOrder).on(
            ExternalOrder.order_uuid
        ).when_not_matched_by_source_update(created_code=pg.lit("MUTATED"))

    # Merge.when_matched_update(by_name=True) skips immutable cols; insert allows them
    merge_sql = pg.compile(
        pg.merge(ExternalOrder)
        .using(ExternalOrder)
        .on(ExternalOrder.order_uuid)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(
            order_uuid=ExternalOrder.order_uuid,
            region_id=ExternalOrder.region_id,
            auth_user_id=ExternalOrder.auth_user_id,
            legacy_customer_id=ExternalOrder.legacy_customer_id,
            unique_auth_user_id=ExternalOrder.unique_auth_user_id,
            uq_auth_user_id=ExternalOrder.uq_auth_user_id,
            partial_auth_user_id=ExternalOrder.partial_auth_user_id,
            created_code=ExternalOrder.created_code,
            audit_meta=ExternalOrder.audit_meta,
            notes=ExternalOrder.notes,
        )
    ).sql
    matched_part, insert_part = merge_sql.split("WHEN NOT MATCHED", 1)
    assert "notes = s.notes" in matched_part
    assert "created_code =" not in matched_part
    assert "audit_meta =" not in matched_part
    assert "created_code" in insert_part
    assert "audit_meta" in insert_part
