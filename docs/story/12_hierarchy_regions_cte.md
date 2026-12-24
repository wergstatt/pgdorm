# Chapter 12 — Mapping the Empire

<!-- dorm:hero -->
**Act III · Chapter 12** · 🕛 Month 3 · 14:00 · ⏱ 9 min read · 🥜🥜🥜🥜◌

`Table.alias()` · `recursive_cte()` · `SEARCH DEPTH FIRST` · `CYCLE` · `except_() / union_all()`

▶ Run it yourself: [`examples/hierarchy_regions_cte.py`](../../examples/hierarchy_regions_cte.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Month 3, 14:00. A giant wall map of Europe is pinned above Management's desk, covered in coloured push-pins and yarn.*
>
> **📝 Management:** "Europe contains Iberia, Iberia contains Portugal and Spain, Portugal contains Lisbon Coast, Spain contains Madrid. Print the whole tree in depth-first order — and tell me which regions still need a dormitory!"
>
> **🦒 Gerald (smug):** Easy! Query `Europe`, then in a recursive Python function query each child's children one level at a time. Hope nobody accidentally points a parent at its own child!
>
> **🦛 Otis (smug):** One `WITH RECURSIVE` query walks the whole tree in **1 RTT**, sorts it depth-first, and catches cycles before they become infinite loops.

## The mission

Trees and hierarchies (`Region.parent_region_id → Region.region_id`) show up everywhere: geographies, org charts, nested categories. Maya solves three classic graph questions in pure typed Python:

1. **Direct parents:** join `Region` to itself with a typed `Region.alias("parent")`,
2. **Full depth-first tree walk:** use `pgd.recursive_cte(...)` with PostgreSQL's native `SEARCH DEPTH FIRST` and `CYCLE` guard,
3. **Set algebra:** find unhosted regions with `pgd.except_(...)` and combine flagship hubs with `pgd.union_all(...)`.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Recursive `async def fetch_children(region_id)` in Python: 1 round trip per node (or per level). Six regions = 7 round trips; a 500-region tree = 501 round trips — and one bad `parent_region_id` creates an infinite recursion that crashes the server with `RecursionError`.

## 1. Seed the European region hierarchy

![European region hierarchy from Europe through Iberia, Portugal and Spain down to Lisbon Coast and Madrid](../assets/art/diagrams/region-tree.svg)

Look at the self-referencing foreign key on `Region` in [`examples/schema/__init__.py`](../../examples/schema/__init__.py):

<!-- dorm:schema Region -->
```python title="examples/schema/ · Region"
class Region(CoreTable):
    region_id: Col[int] = pgd.pk()
    code: Col[Code] = pgd.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pgd.self_fk(
        on_delete=pgd.enums.OnDelete.SET_NULL,
        defer=pgd.enums.DeferMode.DEFERRED,
        default=None,
    )
```
<!-- /dorm:schema -->

First, seed the 6-node European tree and assign Lisbon and Madrid dormitories to their leaf regions:

<!-- dorm:code hierarchy_regions_cte#seed_european_regions -->
```python title="examples/hierarchy_regions_cte.py · seed_european_regions"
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
```
<!-- /dorm:code -->

## 2. Self-joins, `WITH RECURSIVE` (`SEARCH` / `CYCLE`), and set ops

Now traverse the entire empire without a single recursive Python call or raw SQL string:

<!-- dorm:code hierarchy_regions_cte#traverse_regions_and_set_ops -->
```python title="examples/hierarchy_regions_cte.py · traverse_regions_and_set_ops" hl_lines="59 61 63 65"
async def traverse_regions_and_set_ops(pool: pgd.Pool, regions: dict[str, Region]) -> None:
    # 1. Typed self-join via `Region.alias("parent")` lists each region with its direct parent.
    parent = Region.alias("parent")
    direct_q = (
        pgd.select(Region)
        .left_join(parent, via=Region.parent_region_id)
        .columns(Region.code, parent.code)
        .order_by(Region.region_id.asc())
    )

    # 2. WITH RECURSIVE + SEARCH DEPTH FIRST + CYCLE protection (100% typed ORM).
    region_tree = pgd.recursive_cte(
        "region_tree",
        base=pgd.select(Region)
        .columns(Region.region_id, Region.code, Region.name, Region.parent_region_id)
        .where(Region.parent_region_id.is_null()),
        step=lambda self_ref: (
            pgd.select(Region)
            .columns(Region.region_id, Region.code, Region.name, Region.parent_region_id)
            .join_cte(self_ref, Region.parent_region_id, self_ref[Region.region_id])
        ),
        columns=("region_id", "code", "name", "parent_region_id"),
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
            .columns(region_tree[Region.code], region_tree.cycle_flag, depth)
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
```
<!-- /dorm:code -->

**What just happened**

- `parent = Region.alias("parent")` creates a typed table alias so `.left_join(parent, via=Region.parent_region_id)` joins `Region` to itself cleanly (`EU<-ROOT`, `IBER<-EU`, `PT<-IBER`, …).
- `pgd.recursive_cte("region_tree", base=..., step=...)` emits a real `WITH RECURSIVE` query. Passing `search=pgd.SearchClause(order=pgd.enums.SearchOrder.DEPTH, by=(Region.region_id,), set_col="order_col")` adds SQL-standard `SEARCH DEPTH FIRST BY region_id SET order_col`, so sorting by `region_tree.search_col.asc()` yields `['EU@1', 'IBER@2', 'PT@3', 'PT-LIS@4', 'ES@3', 'ES-MAD@4']` automatically!
- Passing `cycle=pgd.CycleClause(columns=(Region.region_id,), set_col="is_cycle", using_col="path")` adds PostgreSQL's `CYCLE region_id SET is_cycle USING path`, exposing typed `region_tree.cycle_flag` and `region_tree.cycle_path` handles while stopping any accidental loop dead in its tracks.
- `pgd.except_(all_regions, hosted_regions)` subtracts regions that already have a dormitory from all regions, returning `['ES', 'EU', 'IBER', 'PT']`.
- `pgd.union_all(...)` combines two parameterized queries while pgdorm's compiler automatically renumbers `$1` and `$2` across arms so parameters never collide.

Look at the recursive CTE PostgreSQL actually ran:

<!-- dorm:sql hierarchy_regions_cte match="WITH RECURSIVE" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/hierarchy_regions_cte.sql
WITH RECURSIVE region_tree (region_id, code, name, parent_region_id) AS (
  SELECT region_id, code, name, parent_region_id
  FROM core.region
  WHERE parent_region_id IS NULL
  UNION ALL
  SELECT region.region_id, region.code, region.name, region.parent_region_id
  FROM core.region
  JOIN region_tree ON region.parent_region_id = region_tree.region_id
)
SEARCH DEPTH FIRST BY region_id SET order_col
CYCLE region_id SET is_cycle USING path
SELECT code, is_cycle, cardinality(path) AS depth
FROM region_tree
ORDER BY order_col ASC;
```
<!-- /dorm:sql -->

> [!TIP]
> **🦛 Otis's basement: automatic parameter renumbering across CTEs and set operations**
>
> When you compose subqueries with `pgd.with_()`, `pgd.union_all()`, `pgd.intersect()`, or `pgd.except_()`, each branch might carry its own `$1, $2` parameters. pgdorm's Rust compiler merges every branch into one unified bind list and renumbers placeholders deterministically (`$1`, `$2`, `$3`, …) before the query ever reaches PostgreSQL.

## What PostgreSQL actually received

<!-- dorm:wire hierarchy_regions_cte -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 4 statements in 1 round trip (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 4 statements pipelined ──
SELECT region.code, parent.code
FROM core.region
LEFT JOIN core.region AS parent ON region.parent_region_id = parent.region_id
ORDER BY region.region_id ASC;
-- → 6 rows
WITH RECURSIVE region_tree (region_id, code, name, parent_region_id) AS (
  SELECT region_id, code, name, parent_region_id
  FROM core.region
  WHERE parent_region_id IS NULL
  UNION ALL
  SELECT region.region_id, region.code, region.name, region.parent_region_id
  FROM core.region
  JOIN region_tree ON region.parent_region_id = region_tree.region_id
)
SEARCH DEPTH FIRST BY region_id SET order_col
CYCLE region_id SET is_cycle USING path
SELECT code, is_cycle, cardinality(path) AS depth
FROM region_tree
ORDER BY order_col ASC;
-- → 6 rows
(
  SELECT code
  FROM core.region
)
EXCEPT
(
  SELECT region.code
  FROM core.dormitory
  JOIN core.region USING (region_id)
)
ORDER BY code ASC;
-- → 4 rows
(
  SELECT name
  FROM core.region
  WHERE region_id = $1
)
UNION ALL
(
  SELECT name
  FROM core.region
  WHERE region_id = $2
)
ORDER BY name ASC;
-- → 2 rows
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Built a typed self-join using `Region.alias("parent")`
> - [x] Walked a full hierarchy in 1 RTT with `pgd.recursive_cte()`
> - [x] Used PostgreSQL `SEARCH DEPTH FIRST` and `CYCLE` protection natively
> - [x] Combined and subtracted queries with `pgd.except_()` and `pgd.union_all()`

> [!TIP]
> **🧪 Try it yourself**
>
> Change `order=pgd.enums.SearchOrder.DEPTH` to `order=pgd.enums.SearchOrder.BREADTH` inside `pgd.SearchClause(...)` in `traverse_regions_and_set_ops`. How does the traversal order of `PT-LIS` and `ES` change?

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/graph/test_recursive_cte.py`](../../tests/integration/graph/test_recursive_cte.py) · [`tests/integration/graph/test_set_ops.py`](../../tests/integration/graph/test_set_ops.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Month 6! Partner OTAs are dumping nightly feeds at midnight, Porto must NEVER see Lisbon's notes, door scanners are firing a million times a month, and the Arctic analytics team just booked a flight."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 11 · The Morning Revenue Digest](11_analytics_revenue_report.md) | [Chapter 13 · The Nightly Feed →](13_staging_and_merge_import.md) |
<!-- /dorm:nav -->
