import pgdorm as pgd
from tests.test_support.dorm import Region
from tests.test_support.factories import DormSeededEnv


async def test_region_self_join_via_typed_alias(dorm_seeded: DormSeededEnv) -> None:
    parent = Region.alias("parent")
    q = (
        pgd.select(Region)
        .join(parent, kind=pgd.enums.JoinKind.LEFT, via=Region.parent_region_id)
        .columns(Region.name, parent.name)
        .order_by(Region.region_id.asc())
        .tag("analytics.region_parents")
    )
    assert await dorm_seeded.pool.all(q) == [
        ("Europe", None),
        ("Iberia", "Europe"),
        ("Portugal", "Iberia"),
        ("Spain", "Iberia"),
    ]
