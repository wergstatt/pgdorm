# Self-referencing Region trees with recursive_cte (SEARCH/CYCLE), self-joins, and set operations.

import asyncio
from datetime import date

import pgdorm as pgd
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Region

SCHEMA = "ex_hierarchy_regions_cte"


class RegionTree(pgd.Shape):
    region_id: pgd.Col[int]
    code: pgd.Col[str]
    name: pgd.Col[str]
    parent_region_id: pgd.Col[int | None]


async def seed_european_regions(pool: pgd.Pool) -> dict[str, Region]:
    # Build the self-referential Europe -> Iberia -> Portugal/Spain region tree.
    europe = await pool.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    iberia = await pool.one(
        pgd.insert(Region)
        .values(Region(code="IBER", name="Iberia", parent_region_id=europe.region_id))
        .returning(Region)
    )
    portugal = await pool.one(
        pgd.insert(Region)
        .values(Region(code="PT", name="Portugal", parent_region_id=iberia.region_id))
        .returning(Region)
    )
    spain = await pool.one(
        pgd.insert(Region)
        .values(Region(code="ES", name="Spain", parent_region_id=iberia.region_id))
        .returning(Region)
    )
    lisbon = await pool.one(
        pgd.insert(Region)
        .values(Region(code="PT-LIS", name="Lisbon Coast", parent_region_id=portugal.region_id))
        .returning(Region)
    )
    madrid = await pool.one(
        pgd.insert(Region)
        .values(Region(code="ES-MAD", name="Madrid", parent_region_id=spain.region_id))
        .returning(Region)
    )
    await pool.execute(
        pgd.insert_many(
            Dormitory,
            [
                Dormitory(
                    region_id=lisbon.region_id,
                    code="LIS",
                    name="The Elephant Dormitory — Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 5, 1),
                ),
                Dormitory(
                    region_id=madrid.region_id,
                    code="MAD",
                    name="The Elephant Dormitory — Madrid",
                    city="Madrid",
                    country="ES",
                    timezone="Europe/Madrid",
                    opened_on=date(2025, 9, 1),
                ),
            ],
        )
    )
    return {
        "EU": europe,
        "IBER": iberia,
        "PT": portugal,
        "ES": spain,
        "PT-LIS": lisbon,
        "ES-MAD": madrid,
    }


async def traverse_regions_and_set_ops(pool: pgd.Pool, regions: dict[str, Region]) -> None:
    # 1. Typed self-join via `Region.alias("parent")` lists each region with its direct parent.
    parent = Region.alias("parent")
    direct_q = (
        pgd.select(Region)
        .left_join(parent, via=Region.parent_region_id)
        .columns(Region.code, parent.code)
        .order_by(Region.region_id.asc())
    )

    # 2. WITH RECURSIVE + typed pgd.Shape + SEARCH DEPTH FIRST + CYCLE protection.
    region_tree = pgd.recursive_cte(
        RegionTree,
        base=pgd.select(Region)
        .columns(Region.region_id, Region.code, Region.name, Region.parent_region_id)
        .where(Region.parent_region_id.is_null()),
        step=lambda self_ref: (
            pgd.select(Region)
            .columns(Region.region_id, Region.code, Region.name, Region.parent_region_id)
            .join_cte(self_ref, Region.parent_region_id, RegionTree.region_id)
        ),
        search=pgd.SearchClause(
            order=pgd.enums.SearchOrder.DEPTH, by=(Region.region_id,), set_col="order_col"
        ),
        cycle=pgd.CycleClause(columns=(Region.region_id,), set_col="is_cycle", using_col="path"),
    )
    depth = pgd.func("cardinality", region_tree.cycle_path, returns=int).alias("depth")
    tree_q = pgd.with_(
        region_tree,
        query=(
            pgd.select(region_tree)
            .columns(RegionTree.code, region_tree.cycle_flag, depth)
            .order_by(region_tree.search_col.asc())
        ),
    )

    # 3. Set operations (EXCEPT & UNION ALL) with automatic parameter renumbering.
    all_regions = pgd.select(Region).columns(Region.code)
    hosted_regions = pgd.select(Dormitory).join(Region, require_using=True).columns(Region.code)
    empty_q = pgd.except_(all_regions, hosted_regions).order_by(Region.code.asc())
    capitals_q = pgd.union_all(
        pgd.select(Region)
        .columns(Region.name)
        .where(Region.region_id == regions["PT-LIS"].region_id),
        pgd.select(Region)
        .columns(Region.name)
        .where(Region.region_id == regions["ES-MAD"].region_id),
    ).order_by(Region.name.asc())

    async with pool.pipeline() as pipe:
        h_direct = pipe.add(direct_q)
        h_tree = pipe.add(tree_q)
        h_empty = pipe.add(empty_q)
        h_capitals = pipe.add(capitals_q)

    pairs = [f"{code}<-{pcode or 'ROOT'}" for code, pcode in h_direct.all()]
    print("direct parents:", ", ".join(pairs))
    # => direct parents: EU<-ROOT, IBER<-EU, PT<-IBER, ES<-IBER, PT-LIS<-PT, ES-MAD<-ES
    print("depth-first hierarchy:", [f"{code}@{d}" for code, _, d in h_tree.all()])
    # => depth-first hierarchy: ['EU@1', 'IBER@2', 'PT@3', 'PT-LIS@4', 'ES@3', 'ES-MAD@4']
    print("regions without a dormitory yet:", [code for (code,) in h_empty.all()])
    # => regions without a dormitory yet: ['ES', 'EU', 'IBER', 'PT']
    print("flagship hubs:", [name for (name,) in h_capitals.all()])
    # => flagship hubs: ['Lisbon Coast', 'Madrid']


async def setup(pool: pgd.Pool) -> dict[str, Region]:
    await pool.create_all(*ACT1_TABLES)
    return await seed_european_regions(pool)


async def run(pool: pgd.Pool, regions: dict[str, Region]) -> None:
    await traverse_regions_and_set_ops(pool, regions)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        regions = await setup(pool)
        await run(pool, regions)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
