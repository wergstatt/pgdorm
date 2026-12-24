import pgdorm as pgd
from pgdorm import typing as pgt
from tests.test_support.dorm import Guest


def check_dto_static_types() -> None:
    create_dto: pgd.Create[Guest] = pgd.Create(
        Guest, email="ada@dorm.test", first_name="Ada", last_name="Tusk"
    )
    model: Guest = create_dto.to_model()
    ins_stmt: pgt.Returning[Guest] = pgd.insert(Guest).values(create_dto).returning(Guest)

    patch: pgd.Patch[Guest] = (
        pgd.Patch(Guest)
        .set(Guest.first_name, "Ada")
        .set(Guest.peanut_points, 0)
        .set(Guest.phone, None)
    )
    pts: int | pgt.UnsetType = patch.get(Guest.peanut_points)
    upd_stmt: pgt.Returning[Guest] = (
        pgd.update(Guest).patch(patch).where(Guest.guest_id == 1).returning(Guest)
    )
    _ = (model, ins_stmt, pts, upd_stmt)
