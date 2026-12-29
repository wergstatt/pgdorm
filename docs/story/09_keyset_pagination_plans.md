# Chapter 9 — The Endless Guest List

<!-- dorm:hero -->
**Act III · Chapter 9** · 🕛 Month 2 · 20:15 · ⏱ 7 min read · 🥜🥜🥜◌◌

`seek_after()` · `keyset pagination` · `explain()` · `Select.include()`

▶ Run it yourself: [`examples/keyset_pagination_plans.py`](../../examples/keyset_pagination_plans.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=desk -->
> *Month 2, 20:15. Reception is scrolling past page 400 of the guest directory. The spinner is hypnotic.*
>
> **👩‍💻 Maya (worried):** Page 1 takes two milliseconds. Page 10,000 takes two seconds — and when a new guest checks in, half the list shifts and appears twice!
>
> **🦒 Gerald (smug):** Just use `OFFSET 200000 LIMIT 20`! Everybody uses `OFFSET`!
>
> **🦛 Otis (smug):** `OFFSET 200000` makes PostgreSQL scan and throw away 200,000 rows every single time. Ask for everything *after the last row you saw* instead.

## The mission

A growing guest directory exposes two silent performance killers: `OFFSET` pagination and fetching nested child lists with repeated queries. Maya fixes both and adds an automated planner check so neither can regress:

1. paginate guests with a **keyset cursor** via `.seek_after(...)` that stays O(log N) on page 10,000,
2. prove with `pool.explain()` that PostgreSQL actually uses the composite `(last_name, guest_id)` index,
3. return a dormitory with its nested sorted rooms in one query via `Select.include(...)`.

> [!WARNING]
> **🦒 Gerald's plan**
>
> `SELECT * FROM guest ORDER BY last_name OFFSET 100000 LIMIT 20`. PostgreSQL has to walk past all 100,000 skipped rows before returning row 100,001 — and if someone inserts `"Aaardvark"` while you're reading page 2, the last row of page 2 reappears as the first row of page 3.

## 1. Keyset pagination that never slows down

![OFFSET scanning and discarding rows linearly versus keyset pagination jumping directly into the B-tree index](../assets/art/diagrams/keyset.svg)

In [`examples/schema/__init__.py`](../../examples/schema/__init__.py), `Guest` declares a composite index matching the sort order: `pgd.Index("last_name", "guest_id")` (named deterministically via `ix_<8-char-hash>`). Adding `guest_id` as a tie-breaker guarantees a strict total order even when two elephants share a last name (like Pip and Dumbo Kinabatangan).

<!-- dorm:code keyset_pagination_plans#paginate_guest_directory -->
```python title="examples/keyset_pagination_plans.py · paginate_guest_directory" hl_lines="7 20 29 39 48 49 50"
async def paginate_guest_directory(pool: pgd.Pool) -> None:
    # Page 1: deterministic tie-breaker on `(last_name, guest_id)` matches the composite index.
    page1 = await pool.all(
        pgd.select(Guest).order_by(Guest.last_name.asc(), Guest.guest_id.asc()).limit(2)
    )
    print("page 1:", [g.full_name for g in page1])
    # => page 1: ['Ada Amboseli', 'Babar Celesteville']

    # Page 2+: `.seek_after(...)` compiles to a sound B-tree keyset predicate matching `.order_by()`
    # and stays O(log N) at page 10,000 with zero skipped/duplicated rows mid-scroll.
    page2_q = (
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .seek_after(page1[-1].last_name, page1[-1].guest_id)
        .limit(2)
        .tag("examples.guest_keyset_page")
    )
    page2 = await pool.all(page2_q)
    print("page 2:", [g.full_name for g in page2])
    # => page 2: ['Jumbo Kalahari', 'Pip Kinabatangan']

    page3 = await pool.all(
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .seek_after(page2[-1].last_name, page2[-1].guest_id)
        .limit(2)
    )
    print("page 3:", [g.full_name for g in page3])
    # => page 3: ['Dumbo Kinabatangan', 'Bram Pleistocene']

    # Bounded UI jumps can still use explicit OFFSET with a documented reason.
    offset_page = await pool.all(
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(2)
        .offset(2, reason="small bounded admin preview")
    )
    print("offset page 2:", [g.full_name for g in offset_page])
    # => offset page 2: ['Jumbo Kalahari', 'Pip Kinabatangan']

    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await pool.explain(page2_q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    print(plan.format_structure())
    # => Limit
    # =>   -> [Outer] Index Scan using ix__guest__last_name__guest_id__itmxwe on guest
    # =>        index_cond: (ROW(last_name, guest_id) > ROW('Celesteville'::text, '5'::bigint))
```
<!-- /dorm:code -->

**What just happened**

- `.seek_after(last_name, guest_id)` compiles to a sound B-tree keyset predicate matching `.order_by(...)` (falling back cleanly to lexicographic predicates for mixed `ASC`/`DESC` or nullable keys).
- Because the tuple order matches the composite index `(last_name, guest_id)`, PostgreSQL jumps straight into the B-tree at the cursor — page 10,000 does the exact same work as page 1.
- Notice Pip Kinabatangan (`page 2`) and Dumbo Kinabatangan (`page 3`): identical `last_name`, cleanly split by `guest_id` with zero skipped or duplicated rows.
- `.tag("examples.guest_keyset_page")` appends a trailing `/* op:examples.guest_keyset_page */` comment so `pg_stat_statements` attributes latency straight back to this code path.
- `plan.assert_no_seq_scan()` and `plan.assert_uses_index(dir_idx)` turn PostgreSQL's index choice into real CI assertions, while `plan.format_structure()` renders a deterministic, cost-free plan tree suitable for code review and Syrupy `.ambr` snapshots (see [Planner Guardrails](../guide/house-rules-and-errors.md#planner-guardrails-poolexplain) and [Testing Your App](20_testing_your_app.md)).

## 2. Nested child collections with `Select.include()`

When an API endpoint wants a dormitory alongside an ordered typed list of its rooms in a single query without row duplication, `Select.include(...)` decorrelates the child aggregation via a materialized CTE (`WITH _pgd_inc_base AS MATERIALIZED`) and a single-probe `= ANY (ARRAY (...))` `LEFT JOIN` with native binary columnar `array_agg(...)`, hydrating directly into your dataclass or Pydantic DTO via `.into(...)`:

<!-- dorm:code keyset_pagination_plans#nested_rooms_with_include -->
```python title="examples/keyset_pagination_plans.py · nested_rooms_with_include" hl_lines="13"
async def nested_rooms_with_include(pool: pgd.Pool) -> None:
    # Select.include() hydrates nested 1:N child collections in 1 RTT without Cartesian row bloat.
    q_inc = (
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
        .where(Dormitory.code == "LIS")
        .into(DormWithRooms)
        .tag("examples.dorm_include_rooms")
    )
    dorm = await pool.one(q_inc)
    first_three = [r.number for r in dorm.rooms[:3]]
    print(f"include nested {len(dorm.rooms)} rooms (first 3: {first_three})")
    # => include nested 12 rooms (first 3: ['101', '102', '103'])
```
<!-- /dorm:code -->

**What just happened**

- PostgreSQL collects only the requested `Room` columns (`number`, `floor`), sorted by `Room.number.asc()`, into native binary columnar `array_agg(...)` vectors in one index-backed probe and hydrates each element directly into `RoomSummary`.
- Even if a dormitory has zero rooms, the outer `LEFT JOIN` preserves the parent row with `NULL` aggregates, which `pgdorm` hydrates cleanly into an empty list (`[]`) instead of dropping the dormitory.

> [!TIP]
> **🦛 Otis's basement: why `ExplainOptions(disable_seqscan=True)` in `explain()`?**
>
> On a tiny 6-row test table, PostgreSQL's cost planner rightly decides a sequential scan of one 8 KB heap page is cheaper than touching an index page plus a heap page. Passing `pgd.ExplainOptions(disable_seqscan=True)` (the default) runs `SET LOCAL enable_seqscan = off` inside a rolled-back `EXPLAIN` transaction so you verify that your index is **structurally usable** (matching columns, operator class, and predicate) without needing to seed a million rows in every unit test.

## What PostgreSQL actually received

<!-- dorm:wire keyset_pagination_plans -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 5 statements in 5 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY last_name ASC, guest_id ASC
LIMIT $1;
-- → 2 rows

-- ── round trip 2 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE (last_name, guest_id) > ($1, $2)
ORDER BY last_name ASC, guest_id ASC
LIMIT $3
/* op:examples.guest_keyset_page */;
-- → 2 rows

-- ── round trip 3 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE (last_name, guest_id) > ($1, $2)
ORDER BY last_name ASC, guest_id ASC
LIMIT $3;
-- → 2 rows

-- ── round trip 4 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY last_name ASC, guest_id ASC
LIMIT $1
OFFSET $2;
-- → 2 rows

-- ── round trip 5 ──
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT code AS _c0, dormitory_id AS _c1
  FROM core.dormitory
  WHERE code = $1
)
SELECT _pgd_inc_base._c0, _inc_rooms._a0, _inc_rooms._a1
FROM _pgd_inc_base
LEFT JOIN (
  SELECT room.dormitory_id AS _k0, array_agg(room.number ORDER BY room.number ASC) AS _a0, array_agg(room.floor ORDER BY room.number ASC) AS _a1
  FROM ops.room AS room
  WHERE room.dormitory_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c1
    FROM _pgd_inc_base
  ))
  GROUP BY room.dormitory_id
) AS _inc_rooms ON _inc_rooms._k0 = _pgd_inc_base._c1
/* op:examples.dorm_include_rooms */;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Paginated with keyset cursors (`.seek_after(...)`)
> - [x] Verified B-tree index usage with `pool.explain()` and `assert_uses_index()`
> - [x] Tagged hot queries with `.tag()` for `pg_stat_statements` visibility
> - [x] Nested ordered child objects in one query with `Select.include(...)`

> [!TIP]
> **🧪 Try it yourself**
>
> Change the `order_by` on `page2_q` to `Guest.first_name.asc(), Guest.guest_id.asc()` and run the script. Watch `plan.assert_uses_index(dir_idx)` catch the mismatch immediately.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/analytics/test_keyset_and_locks.py`](../../tests/integration/analytics/test_keyset_and_locks.py) · [`tests/integration/plans/test_plans.py`](../../tests/integration/plans/test_plans.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** For general O(W·K) index-backed Top-K per group beyond JSON nesting, compose correlated lateral joins with `Select.join_lateral(...)` — see [Field Note 6 · Search, JSON & Advanced DML](field_notes_search_json_and_dml.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"I'm working from the harbour café today. The Wi-Fi ping is 15 ms and loading the desk screen takes forever. Fix the round trips!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Act III · High-Throughput Wire, Queries & Analytics](act3/index.md) | [Chapter 10 · Harbour Wi-Fi →](10_pipelining_prepared_stream.md) |
<!-- /dorm:nav -->
