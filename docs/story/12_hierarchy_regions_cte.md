# Chapter 12 — Mapping the Empire

<!-- dorm:hero -->
**Path 4 · Chapter 12** · 🕛 Month 3 · 14:00 · ⏱ 9 min read · 🥜🥜🥜🥜◌

`Table.alias()` · `recursive_cte()` · `SEARCH DEPTH FIRST` · `CYCLE` · `except_() / union_all()`

▶ Run it yourself: [`examples/157_hierarchy_regions_cte.py`](../../examples/157_hierarchy_regions_cte.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Month 3, 14:00. A giant wall map of Europe is pinned above Management's desk, covered in coloured push-pins and yarn.*
>
> **📝 Management:** "Europe contains Iberia, Iberia contains Portugal and Spain, Portugal contains Lisbon Coast, Spain contains Madrid. Print the whole tree in depth-first order — and tell me which regions still need a dormitory!"
>
> **🐼 Panda (smug):** Easy! Query `Europe`, then in a recursive Python function query each child's children one level at a time. Hope nobody accidentally points a parent at its own child!
>
> **🦀 Ferris (smug):** One `WITH RECURSIVE` query walks the whole tree in **1 RTT**, sorts it depth-first, and catches cycles before they become infinite loops.

## The mission

Trees and hierarchies (`Region.parent_region_id → Region.region_id`) show up everywhere: geographies, org charts, nested categories. Maya solves three classic graph questions in pure typed Python:

1. **Direct parents:** join `Region` to itself with a typed `Region.alias("parent")`,
2. **Full depth-first tree walk:** use `pg.recursive_cte(...)` with PostgreSQL's native `SEARCH DEPTH FIRST` and `CYCLE` guard,
3. **Set algebra:** find unhosted regions with `pg.except_(...)` and combine flagship hubs with `pg.union_all(...)`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Recursive `async def fetch_children(region_id)` in Python: 1 round trip per node (or per level). Six regions = 7 round trips; a 500-region tree = 501 round trips — and one bad `parent_region_id` creates an infinite recursion that crashes the server with `RecursionError`.

## 1. Seed the European region hierarchy

![European region hierarchy from Europe through Iberia, Portugal and Spain down to Lisbon Coast and Madrid](../assets/art/diagrams/region-tree.svg)

Look at the self-referencing foreign key on `Region` in [`examples/schema/__init__.py`](../../examples/schema/__init__.py):

<!-- dorm:schema Region -->
```python title="examples/schema/ · Region"
class Region(CoreTable):
    region_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pg.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.parent_region_id,),
                ref_cols=(cls.region_id,),
                on_delete=pg.enums.OnDelete.SET_NULL,
                deferrable=True,
                initially_deferred=True,
            ),
        )
```
<!-- /dorm:schema -->

First, seed the 6-node European tree and assign Lisbon and Madrid dormitories to their leaf regions:

<!-- dorm:code hierarchy_regions_cte#seed_european_regions -->
```python title="examples/157_hierarchy_regions_cte.py · seed_european_regions"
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
```
<!-- /dorm:code -->

## 2. Self-joins, `WITH RECURSIVE` (`SEARCH` / `CYCLE`), and set ops

Now traverse the entire empire without a single recursive Python call or raw SQL string:

<!-- dorm:code hierarchy_regions_cte#traverse_regions_and_set_ops -->
```python title="examples/157_hierarchy_regions_cte.py · traverse_regions_and_set_ops" hl_lines="12 40 49 62"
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
```
<!-- /dorm:code -->

**What just happened**

- `parent = Region.alias("parent")` creates a typed table alias so `.join(parent, kind="left", via=Region.parent_region_id)` joins `Region` to itself cleanly (`EU<-ROOT`, `IBER<-EU`, `PT<-IBER`, …).
- `pg.recursive_cte("region_tree", base=..., step=...)` emits a real `WITH RECURSIVE` query. Passing `search=("depth", ("region_id",), "order_col")` adds SQL-standard `SEARCH DEPTH FIRST BY "region_id" SET "order_col"`, so sorting by `order_col` yields `['EU', 'IBER', 'PT', 'PT-LIS', 'ES', 'ES-MAD']` automatically!
- Passing `cycle=(("region_id",), "is_cycle", "path")` adds PostgreSQL's `CYCLE "region_id" SET "is_cycle" USING "path"`, stopping any accidental loop in the data dead in its tracks.
- `pg.except_(all_regions, hosted_regions)` subtracts regions that already have a dormitory from all regions, returning `['ES', 'EU', 'IBER', 'PT']`.
- `pg.union_all(...)` combines two parameterized queries while pgdorm's compiler automatically renumbers `$1` and `$2` across arms so parameters never collide.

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
SELECT code, is_cycle
FROM region_tree
ORDER BY order_col ASC;
```
<!-- /dorm:sql -->

> [!TIP]
> **🦀 Ferris' basement: automatic parameter renumbering across CTEs and set operations**
>
> When you compose subqueries with `pg.with_()`, `pg.union_all()`, `pg.intersect()`, or `pg.except_()`, each branch might carry its own `$1, $2` parameters. pgdorm's Rust compiler merges every branch into one unified bind list and renumbers placeholders deterministically (`$1`, `$2`, `$3`, …) before the query ever reaches PostgreSQL.

## What PostgreSQL actually received

<!-- dorm:wire hierarchy_regions_cte -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 38 statements in 12 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 27 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS housekeeping;
CREATE SCHEMA IF NOT EXISTS front_desk;
CREATE OR REPLACE FUNCTION front_desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION front_desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country VARCHAR(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME NOT NULL,
  check_out TIME NOT NULL,
  city_tax NUMERIC(10, 2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk_urpuwojh PRIMARY KEY (dormitory_id),
  CONSTRAINT uq_ivjxbpoj UNIQUE (code),
  CONSTRAINT fk_hemmicsd FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS housekeeping.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_firfkjph PRIMARY KEY (room_id),
  CONSTRAINT uq_shlxfdur UNIQUE (dormitory_id, number),
  CONSTRAINT fk_jwckuaya FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500),
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON housekeeping.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON housekeeping.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS front_desk.guest (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id),
  CONSTRAINT uq_nrhxillz UNIQUE (public_id),
  CONSTRAINT uq_euqhjqyj UNIQUE (email),
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON front_desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_guelbjgz
  ON front_desk.guest USING gin ((front_desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON front_desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON front_desk.guest (loyalty_tier_type_id);
COMMIT;

-- ── round trip 2 ──
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id;
-- → 1 row

-- ── round trip 3 ──
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id;
-- → 1 row

-- ── round trip 4 ──
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id;
-- → 1 row

-- ── round trip 5 ──
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id;
-- → 1 row

-- ── round trip 6 ──
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id;
-- → 1 row

-- ── round trip 7 ──
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id;
-- → 1 row

-- ── round trip 8 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, ord)
ORDER BY u.ord;
-- → 2 affected

-- ── round trip 9 ──
SELECT region.code, parent.code
FROM core.region
LEFT JOIN core.region AS parent ON region.parent_region_id = parent.region_id
ORDER BY region.region_id ASC;
-- → 6 rows

-- ── round trip 10 ──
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
SELECT code, is_cycle
FROM region_tree
ORDER BY order_col ASC;
-- → 6 rows

-- ── round trip 11 ──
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

-- ── round trip 12 ──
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
> - [x] Walked a full hierarchy in 1 RTT with `pg.recursive_cte()`
> - [x] Used PostgreSQL `SEARCH DEPTH FIRST` and `CYCLE` protection natively
> - [x] Combined and subtracted queries with `pg.except_()` and `pg.union_all()`

> [!TIP]
> **🧪 Try it yourself**
>
> Change `search=("depth", ("region_id",), "order_col")` to `search=("breadth", ("region_id",), "order_col")` in `traverse_regions_and_set_ops`. How does the traversal order of `PT-LIS` and `ES` change?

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
