from decimal import Decimal

import pgdorm as pg
from tests.integration.runtime.web.schema import Invoice


def check_dto_static_types() -> None:
    create_dto: pg.Create[Invoice] = pg.Create.of(Invoice, code="INV-1", amount=Decimal("10.00"))
    model: Invoice = create_dto.to_model()
    ins_stmt: pg.Returning[Invoice] = pg.insert(Invoice).values(create_dto).returning(Invoice)

    patch: pg.Patch[Invoice] = (
        pg.Patch.of(Invoice)
        .set(Invoice.amount, Decimal("20.00"))
        .set(Invoice.discount, 0)
        .set(Invoice.note, None)
    )
    amt: Decimal | pg.UnsetType = patch.get(Invoice.amount)
    upd_stmt: pg.Returning[Invoice] = (
        pg.update(Invoice).patch(patch).where(Invoice.invoice_id == 1).returning(Invoice)
    )
    _ = (model, ins_stmt, amt, upd_stmt)
