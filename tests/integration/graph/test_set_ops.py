import pgdorm as pgd
from tests.test_support.dorm import Region
from tests.test_support.factories import DormSeededEnv


async def test_set_operations_chaining_and_hydrated_ctes(dorm_seeded: DormSeededEnv) -> None:
    europe, _iberia, portugal, _spain = dorm_seeded.seed.regions
    q_eu = pgd.select(Region).columns(Region.name).where(Region.region_id == europe.region_id)
    q_pt = pgd.select(Region).columns(Region.name).where(Region.region_id == portugal.region_id)
    q_all = pgd.select(Region).columns(Region.name)

    assert await dorm_seeded.pool.all(
        pgd.union_all(q_eu, q_pt).order_by(Region.name.asc()).tag("graph.union_regions")
    ) == [("Europe",), ("Portugal",)]

    assert sorted(str(r[0]) for r in await dorm_seeded.pool.all(pgd.union(q_eu, q_pt))) == [
        "Europe",
        "Portugal",
    ]
    assert [r[0] for r in await dorm_seeded.pool.all(pgd.intersect(q_eu, q_all))] == ["Europe"]
    assert sorted(str(r[0]) for r in await dorm_seeded.pool.all(pgd.except_(q_all, q_eu))) == [
        "Iberia",
        "Portugal",
        "Spain",
    ]

    chained = (
        pgd.union(q_eu, q_all)
        .union(q_eu)
        .union_all(q_eu)
        .limit(2, allow_unordered=True, reason="verify chained set-op row count")
    )
    assert len(await dorm_seeded.pool.all(chained)) == 2
    assert [r[0] for r in await dorm_seeded.pool.all(pgd.union(q_eu, q_all).intersect(q_eu))] == [
        "Europe"
    ]
    assert [r[0] for r in await dorm_seeded.pool.all(pgd.union(q_pt, q_eu).except_(q_eu))] == [
        "Portugal"
    ]

    # Non-recursive CTE + hydrated WithQuery[Region] and SetOp[Region]
    c_reg = pgd.cte("c_reg", pgd.select(Region).columns(Region.name))
    assert c_reg[Region.name]._col_ref == ("c_reg", "name")
    assert (
        len(
            await dorm_seeded.pool.all(
                pgd.with_(
                    c_reg,
                    query=pgd.union(q_eu, q_all).limit(
                        1, allow_unordered=True, reason="verify CTE + union limit 1"
                    ),
                )
            )
        )
        == 1
    )

    hydrated_with = await dorm_seeded.pool.all(
        pgd.with_(c_reg, query=pgd.select(Region).where(Region.code == "EU"))
    )
    assert [r.name for r in hydrated_with] == ["Europe"]

    hydrated_union = await dorm_seeded.pool.all(
        pgd.union_all(
            pgd.select(Region).where(Region.code == "EU"),
            pgd.select(Region).where(Region.code == "PT"),
        )
    )
    assert sorted(r.name for r in hydrated_union) == ["Europe", "Portugal"]
