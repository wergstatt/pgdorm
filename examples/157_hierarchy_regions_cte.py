# Self-referencing Region trees with recursive_cte (SEARCH/CYCLE), self-joins, and set operations.

import asyncio
from datetime import date

import pgdorm as pg
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Region

SCHEMA = "ex_hierarchy_regions_cte"


async def seed_european_regions(pool: pg.Pool) -> dict[str, Region]:
    europe = await pool.one(
        pg.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    iberia = await pool.one(
        pg.insert(Region)
        .values(Region(code="IBER", name="Iberia", parent_region_id=europe.region_id))
        .returning(Region)
    )
    portugal = await pool.one(
        pg.insert(Region)
        .values(Region(code="PT", name="Portugal", parent_region_id=iberia.region_id))
        .returning(Region)
    )
    spain = await pool.one(
        pg.insert(Region)
        .values(Region(code="ES", name="Spain", parent_region_id=iberia.region_id))
        .returning(Region)
    )
    lisbon = await pool.one(
        pg.insert(Region)
        .values(Region(code="PT-LIS", name="Lisbon Coast", parent_region_id=portugal.region_id))
        .returning(Region)
    )
    madrid = await pool.one(
        pg.insert(Region)
        .values(Region(code="ES-MAD", name="Madrid", parent_region_id=spain.region_id))
        .returning(Region)
    )
    await pool.execute(
        pg.insert_many(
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


async def traverse_regions_and_set_ops(pool: pg.Pool, regions: dict[str, Region]) -> None:
    # 1. Typed self-join via `Region.alias("parent")` lists each region with its direct parent.
    parent = Region.alias("parent")
    direct_parents = await pool.all(
        pg.select(Region)
        .join(parent, kind=pg.enums.JoinKind.LEFT, via=Region.parent_region_id)
        .columns(Region.code, parent.code)
        .order_by(Region.region_id.asc())
    )
    pairs = [f"{code}<-{pcode or 'ROOT'}" for code, pcode in direct_parents]
    print("direct parents:", ", ".join(pairs))
    # => direct parents: EU<-ROOT, IBER<-EU, PT<-IBER, ES<-IBER, PT-LIS<-PT, ES-MAD<-ES

    # 2. WITH RECURSIVE + SEARCH DEPTH FIRST + CYCLE protection (100% typed ORM).
    region_tree = pg.recursive_cte(
        "region_tree",
        base=pg.select(Region)
        .columns(Region.region_id, Region.code, Region.name, Region.parent_region_id)
        .where(Region.parent_region_id.is_null()),
        step=lambda self_ref: (
            pg.select(Region)
            .columns(Region.region_id, Region.code, Region.name, Region.parent_region_id)
            .join_cte(self_ref, Region.parent_region_id, self_ref.col("region_id"))
        ),
        columns=("region_id", "code", "name", "parent_region_id"),
        search=(pg.enums.SearchOrder.DEPTH, ("region_id",), "order_col"),
        cycle=(("region_id",), "is_cycle", "path"),
    )
    tree_rows = await pool.all(
        pg.with_(
            region_tree,
            query=(
                pg.select(region_tree)
                .columns(region_tree.col("code"), region_tree.col("is_cycle"))
                .order_by(region_tree.col("order_col").asc())
            ),
        )
    )
    print("depth-first hierarchy:", [code for code, _ in tree_rows])
    # => depth-first hierarchy: ['EU', 'IBER', 'PT', 'PT-LIS', 'ES', 'ES-MAD']

    # 3. Set operations (EXCEPT & UNION ALL) with automatic parameter renumbering.
    all_regions = pg.select(Region).columns(Region.code)
    hosted_regions = pg.select(Dormitory).join(Region, require_using=True).columns(Region.code)
    empty_regions = await pool.all(
        pg.except_(all_regions, hosted_regions).order_by(pg.col_ref("code").asc())
    )
    print("regions without a dormitory yet:", [code for (code,) in empty_regions])
    # => regions without a dormitory yet: ['ES', 'EU', 'IBER', 'PT']

    both_capitals = await pool.all(
        pg.union_all(
            pg.select(Region)
            .columns(Region.name)
            .where(Region.region_id == regions["PT-LIS"].region_id),
            pg.select(Region)
            .columns(Region.name)
            .where(Region.region_id == regions["ES-MAD"].region_id),
        ).order_by(pg.col_ref("name").asc())
    )
    print("flagship hubs:", [name for (name,) in both_capitals])
    # => flagship hubs: ['Lisbon Coast', 'Madrid']


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)
    regions = await seed_european_regions(pool)
    await traverse_regions_and_set_ops(pool, regions)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
