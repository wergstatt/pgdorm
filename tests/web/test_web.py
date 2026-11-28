from datetime import UTC, datetime
from decimal import Decimal
from enum import IntEnum
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Response
from pydantic import BaseModel, TypeAdapter

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.web.schema import Invoice, InvoiceStatus, InvoiceStatusType


class PatchInvoiceResponse(BaseModel):
    invoice: Invoice
    dirty_fields: list[str]
    dirty_mask: int


class PatchDeltaResponse(BaseModel):
    old_amount: Decimal
    new_amount: Decimal
    net_amount: Decimal


def _build_app(db: TestDB) -> FastAPI:
    app = FastAPI(title="pgdorm illustrative API")

    @app.post("/invoices")
    async def create_invoice(body: pg.Create[Invoice]) -> Invoice:
        return await db.one(
            pg.insert(Invoice).values(body).returning(Invoice).tag("web.create_invoice")
        )

    @app.get("/invoices/{invoice_id}")
    async def get_invoice(invoice_id: int) -> Invoice:
        return await db.one(
            pg.select(Invoice).where(Invoice.invoice_id == invoice_id).tag("web.get_invoice")
        )

    @app.get("/invoices-raw")
    async def list_invoices_raw() -> Response:
        payload = await db.json(
            pg.select(Invoice).order_by(Invoice.invoice_id.asc()).tag("web.list_invoices_json")
        )
        return Response(content=payload, media_type="application/json")

    @app.get("/invoices-raw/{invoice_id}")
    async def get_invoice_raw(invoice_id: int) -> Response:
        payload = await db.json_one(
            pg.select(Invoice).where(Invoice.invoice_id == invoice_id).tag("web.get_invoice_json")
        )
        return Response(content=payload, media_type="application/json")

    @app.patch("/invoices/{invoice_id}")
    async def patch_invoice(invoice_id: int, body: pg.Patch[Invoice]) -> PatchInvoiceResponse:
        updated = await db.one(
            pg.update(Invoice)
            .patch(body)
            .where(Invoice.invoice_id == invoice_id)
            .returning(Invoice)
            .tag("web.patch_invoice")
        )
        return PatchInvoiceResponse(
            invoice=updated,
            dirty_fields=list(body.dirty_fields()),
            dirty_mask=body.dirty_mask,
        )

    @app.patch("/invoices/{invoice_id}/delta")
    async def patch_invoice_delta(invoice_id: int, body: pg.Patch[Invoice]) -> PatchDeltaResponse:
        old_amount, new_amount, net_amount = await db.one(
            pg.update(Invoice)
            .patch(body)
            .where(Invoice.invoice_id == invoice_id)
            .returning(pg.old(Invoice.amount), pg.new(Invoice.amount), Invoice.net_amount)
            .tag("web.patch_invoice_delta")
        )
        return PatchDeltaResponse(
            old_amount=old_amount,
            new_amount=new_amount,
            net_amount=net_amount,
        )

    return app


async def test_fastapi_pydantic_protocol_end_to_end(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(InvoiceStatusType, Invoice)
    app = _build_app(pg_db)
    transport = httpx.ASGITransport(app=app)

    win_start = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    win_end = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. POST Create[Invoice] -> slotted Invoice response in 1 RTT
        async with pg_db.trace() as tr_post:
            resp = await client.post(
                "/invoices",
                json={
                    "code": "INV-2026-001",
                    "status": int(InvoiceStatus.OPEN),
                    "amount": "150.00",
                    "discount": 25,
                    "tax_exempt": True,
                    "note": "initial draft",
                    "billing_window": {
                        "lower": win_start.isoformat(),
                        "upper": win_end.isoformat(),
                        "lower_inc": True,
                        "upper_inc": False,
                    },
                    "meta": {"region": "eu"},
                },
            )
        assert resp.status_code == 200, resp.text
        assert tr_post.rtts == 1
        created = resp.json()
        inv_id = created["invoice_id"]
        assert created["code"] == "INV-2026-001"
        assert created["status"] == InvoiceStatus.OPEN
        assert Decimal(str(created["amount"])) == Decimal("150.00")
        assert Decimal(str(created["net_amount"])) == Decimal("125.00")
        assert created["created_at"] is not None
        assert created["billing_window"]["lower_inc"] is True
        assert created["billing_window"]["upper_inc"] is False

        # 2. Validation rejections on Create[Invoice]: MaxLen, Numeric scale, server_managed/PK
        bad_len = await client.post("/invoices", json={"code": "x" * 33, "amount": "10.00"})
        assert bad_len.status_code == 422
        bad_scale = await client.post("/invoices", json={"code": "INV-BAD", "amount": "10.123"})
        assert bad_scale.status_code == 422
        bad_extra = await client.post(
            "/invoices",
            json={
                "invoice_id": 999,
                "code": "INV-EXTRA",
                "amount": "10.00",
            },
        )
        assert bad_extra.status_code == 422
        bad_server_col = await client.post(
            "/invoices",
            json={
                "code": "INV-SRV",
                "amount": "10.00",
                "created_at": win_start.isoformat(),
            },
        )
        assert bad_server_col.status_code == 422

        # 3. PATCH 3-state semantics: explicit falsy (0, False, "") kept; omitted untouched
        async with pg_db.trace() as tr_patch:
            resp_falsy = await client.patch(
                f"/invoices/{inv_id}",
                json={"amount": "180.00", "discount": 0, "tax_exempt": False, "note": ""},
            )
        assert resp_falsy.status_code == 200, resp_falsy.text
        assert tr_patch.rtts == 1
        body_falsy = resp_falsy.json()
        assert body_falsy["dirty_fields"] == ["amount", "discount", "tax_exempt", "note"]
        assert body_falsy["invoice"]["code"] == "INV-2026-001"
        assert body_falsy["invoice"]["discount"] == 0
        assert body_falsy["invoice"]["tax_exempt"] is False
        assert body_falsy["invoice"]["note"] == ""
        assert Decimal(str(body_falsy["invoice"]["net_amount"])) == Decimal("180.00")

        # 3b. PG 18 RETURNING OLD/NEW delta via Patch[Invoice] in 1 RTT
        async with pg_db.trace() as tr_delta:
            resp_delta = await client.patch(
                f"/invoices/{inv_id}/delta",
                json={"amount": "200.00"},
            )
        assert resp_delta.status_code == 200, resp_delta.text
        assert tr_delta.rtts == 1
        delta_json = resp_delta.json()
        assert Decimal(str(delta_json["old_amount"])) == Decimal("180.00")
        assert Decimal(str(delta_json["new_amount"])) == Decimal("200.00")
        assert Decimal(str(delta_json["net_amount"])) == Decimal("200.00")

        # 4. PATCH explicit null clears nullable `note`, while null on NOT NULL `amount` -> 422
        resp_null_ok = await client.patch(f"/invoices/{inv_id}", json={"note": None})
        assert resp_null_ok.status_code == 200, resp_null_ok.text
        assert resp_null_ok.json()["dirty_fields"] == ["note"]
        assert resp_null_ok.json()["invoice"]["note"] is None

        resp_null_err = await client.patch(f"/invoices/{inv_id}", json={"amount": None})
        assert resp_null_err.status_code == 422

        resp_ro_err = await client.patch(
            f"/invoices/{inv_id}", json={"created_at": win_start.isoformat()}
        )
        assert resp_ro_err.status_code == 422

        # 5. GET returns slotted Invoice serialized directly via __get_pydantic_core_schema__
        async with pg_db.trace() as tr_get:
            resp_get = await client.get(f"/invoices/{inv_id}")
        assert resp_get.status_code == 200
        assert tr_get.rtts == 1
        assert resp_get.json()["note"] is None

        # 5b. Zero-hydration Rust JSON endpoints (`db.json` & `db.json_one`) match Pydantic JSON
        async with pg_db.trace() as tr_raw:
            resp_raw_list = await client.get("/invoices-raw")
            resp_raw_one = await client.get(f"/invoices-raw/{inv_id}")
        assert resp_raw_list.status_code == 200
        assert resp_raw_one.status_code == 200
        assert tr_raw.rtts == 2
        assert resp_raw_list.json() == [resp_raw_one.json()]
        raw_inv = TypeAdapter(Invoice).validate_json(resp_raw_one.content)
        assert raw_inv.invoice_id == inv_id
        assert raw_inv.code == "INV-2026-001"
        assert raw_inv.amount == Decimal("200.00")
        assert raw_inv.net_amount == Decimal("200.00")
        assert raw_inv.billing_window is not None
        assert raw_inv.billing_window.lower == win_start

    with pytest.raises(LookupError, match="Expected exactly 1 row"):
        await pg_db.json_one(pg.select(Invoice).where(Invoice.invoice_id == -1))

    # 6. Zero Pydantic overhead on DB hydration: slotted pg.Table, never BaseModel, no __dict__
    hydrated = await pg_db.one(pg.select(Invoice).where(Invoice.invoice_id == inv_id))
    assert not isinstance(hydrated, BaseModel)
    assert not hasattr(hydrated, "__dict__")
    assert hydrated.billing_window is not None
    assert hydrated.billing_window.lower == win_start
    assert hydrated.billing_window.upper == win_end

    # Direct TypeAdapter(Invoice) JSON round-trip preserves slotted pg.Table + Range[datetime]
    inv_adapter: TypeAdapter[Invoice] = TypeAdapter(Invoice)
    roundtripped = inv_adapter.validate_json(inv_adapter.dump_json(hydrated))
    assert roundtripped == hydrated
    assert not hasattr(roundtripped, "__dict__")

    # 7. OpenAPI schema assertions (clean titles, excluded read-only cols, MaxLen, 3-state Patch)
    openapi = app.openapi()
    schemas = openapi["components"]["schemas"]
    assert "Invoice" in schemas
    assert "InvoiceCreate" in schemas
    assert "InvoicePatch" in schemas

    create_props = schemas["InvoiceCreate"]["properties"]
    assert "invoice_id" not in create_props
    assert "created_at" not in create_props
    assert "net_amount" not in create_props
    assert create_props["code"]["maxLength"] == 32
    assert set(schemas["InvoiceCreate"]["required"]) == {"code", "amount"}

    patch_schema = schemas["InvoicePatch"]
    patch_props = patch_schema["properties"]
    assert "required" not in patch_schema
    assert "invoice_id" not in patch_props
    assert "created_at" not in patch_props
    assert "net_amount" not in patch_props
    assert patch_props["code"]["maxLength"] == 32
    # Nullable `note` allows null in OpenAPI, non-nullable `amount` does not
    assert any(opt.get("type") == "null" for opt in patch_props["note"]["anyOf"])
    assert not any(opt.get("type") == "null" for opt in patch_props["amount"]["anyOf"])

    if pg_info.major_version == 18:
        q_patch = (
            pg.update(Invoice)
            .patch(
                pg.Patch.of(Invoice)
                .set(Invoice.amount, Decimal("180.00"))
                .set(Invoice.discount, 0)
                .set(Invoice.note, None)
            )
            .where(Invoice.invoice_id == inv_id)
            .returning(Invoice)
            .tag("web.patch_invoice")
        )
        plan_patch = await pg_db.explain(q_patch, disable_seqscan=True)
        q_get = pg.select(Invoice).where(Invoice.invoice_id == inv_id).tag("web.get_invoice")
        plan_get = await pg_db.explain(q_get, disable_seqscan=True)
        readme_md, schema_svg = render_scenario_readme(
            title="Zero-Dependency Pydantic v2 Protocol & Illustrative FastAPI App",
            overview=(
                "`pg.Table`, `pg.Range[T]`, `pg.Create[T]`, and 3-state `pg.Patch[T]` implement "
                "Pydantic v2's lazy `__get_pydantic_core_schema__` protocol with **zero runtime "
                "dependencies** (`dependencies = []`) and **zero FastAPI-specific code**. DB "
                "hydration remains slotted (~200 B/row, never inheriting `BaseModel`), while "
                "FastAPI, Litestar, FastMCP, and OpenAPI validate JSON, serialize models, and "
                "enforce `MaxLen`, `Numeric`, `server_managed`, and 3-state `PATCH` semantics "
                '(`UNSET` vs `None` vs falsy `0`/`False`/`""`).'
            ),
            tables=[InvoiceStatusType, Invoice],
            records=[
                SpecRecord(
                    test_name="patch_invoice_3state",
                    sql=plan_patch.sql,
                    rtts=1,
                    plan_summary=plan_patch.summary(),
                ),
                SpecRecord(
                    test_name="get_invoice_by_pk",
                    sql=plan_get.sql,
                    rtts=1,
                    plan_summary=plan_get.summary(),
                ),
            ],
            test_file="test_web.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


def test_pure_python_patch_and_create_dto_invariants() -> None:
    # Fluent Col[V]-typed Patch builder (works with zero Pydantic installed)
    p0 = pg.Patch.of(Invoice)
    assert not p0
    assert p0.dirty_mask == 0
    assert p0.get(Invoice.amount) is pg.UNSET

    p1 = p0.set(Invoice.note, None).set(Invoice.discount, 0).set(Invoice.amount, Decimal("42.50"))
    assert bool(p1)
    assert not p0  # immutable-style builder
    assert p1.dirty_fields() == ("amount", "discount", "note")  # canonical schema ordinal order!
    assert p1.get(Invoice.amount) == Decimal("42.50")
    assert p1.get(Invoice.discount) == 0
    assert p1.get(Invoice.note) is None
    assert p1.get(Invoice.code) is pg.UNSET
    assert p1.dirty_mask == (
        (1 << Invoice.__pg_column_order__.index("amount"))
        | (1 << Invoice.__pg_column_order__.index("discount"))
        | (1 << Invoice.__pg_column_order__.index("note"))
    )

    # Guardrails: empty patch, read-only columns, NOT NULL -> None
    with pytest.raises(ValueError, match="empty Patch"):
        pg.update(Invoice).patch(p0)

    with pytest.raises(ValueError, match="read-only"):
        p0.set(Invoice.invoice_id, 1)

    with pytest.raises(ValueError, match="read-only"):
        p0.set(Invoice.created_at, datetime.now(UTC))

    with pytest.raises(TypeError, match="NOT NULL"):
        pg.Patch(Invoice, amount=None)

    # Create[T] excludes identity, generated, and server_managed columns
    c = pg.Create.of(Invoice, code="INV-LOCAL", amount=Decimal("10.00"))
    model = c.to_model()
    assert isinstance(model, Invoice)
    assert model.code == "INV-LOCAL"
    assert [getattr(model, name) for name in ("invoice_id", "created_at")] == [None, None]
    assert c.target is Invoice
    assert c.to_dict()["code"] == "INV-LOCAL"
    assert c.code == "INV-LOCAL"
    assert c.note is pg.UNSET
    assert "Create[Invoice]" in repr(c)
    assert c == pg.Create.of(Invoice, code="INV-LOCAL", amount=Decimal("10.00"))
    assert c != "not-a-create"

    assert p1.amount == Decimal("42.50")
    assert p1.code is pg.UNSET
    assert "Patch[Invoice]" in repr(p1)
    assert p1 == pg.Patch(Invoice, amount=Decimal("42.50"), discount=0, note=None)
    assert p1 != "not-a-patch"
    assert p1.set(Invoice.code, pg.UNSET) is p1

    # Pydantic dump round-trip on Create[T] & Patch[T]
    assert TypeAdapter(pg.Create[Invoice]).dump_python(c)["code"] == "INV-LOCAL"
    assert TypeAdapter(pg.Patch[Invoice]).dump_python(p1)["discount"] == 0


def test_pydantic_range_sti_and_single_column_table_round_trip() -> None:
    # 1. Range[int] and Range[datetime] Pydantic JSON/dict round-trip
    int_range_ta = TypeAdapter(pg.Range[int])
    parsed = int_range_ta.validate_json(
        '{"lower": 10, "upper": 20, "lower_inc": true, "upper_inc": false}'
    )
    assert parsed == pg.Range(lower=10, upper=20, lower_inc=True, upper_inc=False)
    dumped = int_range_ta.dump_python(parsed)
    assert dumped == {
        "lower": 10,
        "upper": 20,
        "lower_inc": True,
        "upper_inc": False,
        "empty": False,
    }
    assert int_range_ta.validate_python(parsed) is parsed

    # 2. Single-column table Pydantic validation & serialization
    class Solo(pg.Table, name="solo"):
        solo_id: pg.Col[int] = pg.pk()

    solo_ta = TypeAdapter(Solo)
    s_inst = solo_ta.validate_python({"solo_id": 7})
    assert isinstance(s_inst, Solo)
    assert s_inst.solo_id == 7
    assert solo_ta.dump_python(s_inst) == {"solo_id": 7}

    # 3. STI polymorphic Table + Create/Patch discriminator handling in Pydantic
    class PayKind(IntEnum):
        CARD = 1
        WIRE = 2

    class PayKindType(pg.TypeTable, name="pay_kind", enum=PayKind):
        pay_kind_id: pg.Col[PayKind] = pg.pk()

    class PayBase(pg.Table, name="pay_base"):
        pay_base_id: pg.Col[int] = pg.pk(default=pg.identity())
        pay_kind_id: pg.Col[PayKind] = pg.discriminator(PayKindType.pay_kind_id)
        amount: pg.Col[Decimal] = pg.col()
        fee: pg.Col[Decimal] = pg.generated("amount * 0.02", mode="virtual")

    class CardPay(PayBase, variant=PayKind.CARD):
        last4: pg.Col[str | None] = pg.col(default=None)

    class WirePay(PayBase, variant=PayKind.WIRE):
        iban: pg.Col[str | None] = pg.col(default=None)

    pay_ta = TypeAdapter(PayBase)
    card = pay_ta.validate_python(
        {"pay_base_id": 1, "pay_kind_id": 1, "amount": "50.00", "fee": "1.00", "last4": "4242"}
    )
    assert isinstance(card, CardPay)
    assert card.last4 == "4242"
    assert card.fee == Decimal("1.00")
    assert pay_ta.dump_python(card)["last4"] == "4242"

    # Create[CardPay] & Patch[CardPay] exclude the discriminator automatically
    c_card = pg.Create.of(CardPay, amount=Decimal("10.00"), last4="1234")
    assert "pay_kind_id" not in c_card.to_dict()
    p_card = pg.Patch(CardPay, last4="9999")
    assert p_card.dirty_fields() == ("last4",)
    assert isinstance(WirePay(amount=Decimal("20.00"), iban="DE00"), WirePay)
