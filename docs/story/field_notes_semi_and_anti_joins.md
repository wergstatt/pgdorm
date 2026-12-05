# Field Note 8 — Who's Actually Checked In? (Semi-Joins & Anti-Joins)

<!-- dorm:hero -->
**Field Notes · Design & Internals** · 🕛 Post-Launch · 18:45 · ⏱ 4 min read · 🥜🥜🥜◌◌

`Select.semi_join()` · `Select.anti_join()` · `NULL-safe NOT EXISTS` · `Self-join Table.alias()` · `EXPLAIN Anti Join`

▶ Run it yourself: [`examples/155_semi_and_anti_joins.py`](../../examples/155_semi_and_anti_joins.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 18:45. The front desk asks for two simple lists: "guests currently checked in" and "leaf regions with no sub-regions." A quick `JOIN` prints Dumbo twice because he booked two rooms, and a naive `NOT IN` returns zero rows because Iberia's `parent_region_id` is `NULL`.*
>
> **👩‍💻 Maya (neutral):** PostgreSQL doesn't have `SEMI JOIN` or `ANTI JOIN` keywords in SQL syntax — people either reach for `JOIN ... DISTINCT` or get burned by `NOT IN` and `NULL`s.
>
> **🦀 Ferris (smug):** PostgreSQL's *planner* has native Semi Join and Anti Join nodes — it triggers them from `EXISTS` and `NOT EXISTS`. `Select.semi_join()` and `Select.anti_join()` give you auto-FK resolution, `where=` filtering, FK index linting, and clean indented `EXISTS` SQL in one line.

## 1. Why `semi_join()` Beats `JOIN` + `DISTINCT`

When you only care whether a matching row exists in another table (and don't want to project its columns), a regular `JOIN` multiplies every outer row by the number of matching children. Adding `DISTINCT` papers over the bug while forcing PostgreSQL to hash or sort the entire widened result.

`Select.semi_join(target, *, via=None, on=None, where=None)` resolves the foreign key automatically (just like `.join()`), enforces `JoinLintError` on unindexed FKs, and compiles to a correlated `EXISTS (SELECT 1 FROM ...)` predicate — so outer rows are **never** duplicated and PostgreSQL stops scanning as soon as the first match is found.

`Select.anti_join(target, *, via=None, on=None, where=None)` compiles to `NOT EXISTS (SELECT 1 FROM ...)`, which PostgreSQL flattens into a native **Hash / Merge / Nested Loop Anti Join** and which is **strictly `NULL`-safe** — unlike `NOT IN (SELECT nullable_col ...)`, which silently returns zero rows whenever the subquery yields a single `NULL`.

<!-- dorm:code semi_and_anti_joins#query_semi_and_anti_joins -->
```python title="examples/155_semi_and_anti_joins.py · query_semi_and_anti_joins" hl_lines="9 16 27 33"
async def query_semi_and_anti_joins(pool: pg.Pool) -> None:
    # 1. semi_join: Dumbo appears once even with two checked-in bookings (no DISTINCT hack).
    checked_in_guests = await pool.all(
        pg.select(Guest)
        .semi_join(Booking, where=Booking.booking_status_type_id == BookingStatus.CHECKED_IN)
        .order_by(Guest.first_name.asc())
    )
    print(f"checked_in_guests={[g.first_name for g in checked_in_guests]}")
    # => checked_in_guests=['Dumbo']

    # 2. anti_join: guests who have zero bookings at all.
    unbooked_guests = await pool.all(
        pg.select(Guest).anti_join(Booking).order_by(Guest.first_name.asc())
    )
    print(f"unbooked_guests={[g.first_name for g in unbooked_guests]}")
    # => unbooked_guests=['Horton']

    # 3. Self anti_join with Table.alias(): leaf regions with no children.
    #    Completely NULL-safe even though Region.parent_region_id contains NULL (Iberia).
    child_region = Region.alias("child_region")
    leaf_regions = await pool.all(
        pg.select(Region)
        .anti_join(child_region, via=child_region.parent_region_id)
        .order_by(Region.code.asc())
    )
    print(f"leaf_regions={[r.code for r in leaf_regions]}")
    # => leaf_regions=['PT-LIS', 'PT-OPO']

    # 4. Planner proof: PostgreSQL flattens both into native joins (zero correlated SubPlan).
    anti_plan = await pool.explain(pg.select(Guest).anti_join(Booking))
    has_native_anti = "Anti" in anti_plan.raw_json and "SubPlan" not in anti_plan.raw_json
    print(f"anti_has_native_join={has_native_anti}")
    # => anti_has_native_join=True
```
<!-- /dorm:code -->

---

## 2. Indented `EXISTS` & `NOT EXISTS` on the Wire

Look at the exact SQL `pgdorm` emits for a filtered `semi_join` and a self-referencing `anti_join`:

<!-- dorm:sql semi_and_anti_joins match="WHERE EXISTS (" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/semi_and_anti_joins.sql
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM front_desk.guest
WHERE EXISTS (
  SELECT 1
  FROM front_desk.booking
  WHERE booking.primary_guest_id = guest.guest_id AND booking.booking_status_type_id = $1
)
ORDER BY first_name ASC;
```
<!-- /dorm:sql -->

<!-- dorm:sql semi_and_anti_joins match="FROM core.region AS child_region" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/semi_and_anti_joins.sql
SELECT region_id, code, name, parent_region_id
FROM core.region
WHERE NOT EXISTS (
  SELECT 1
  FROM core.region AS child_region
  WHERE child_region.parent_region_id = region.region_id
)
ORDER BY code ASC;
```
<!-- /dorm:sql -->

---

## 3. Rules of Thumb

| Question | Idiomatic `pgdorm` call | Why |
| :--- | :--- | :--- |
| "Outer rows that have ≥ 1 matching child" | `.semi_join(Child, where=...)` | Never duplicates outer rows; short-circuits on first match. |
| "Outer rows with 0 matching children" | `.anti_join(Child, where=...)` | Compiles to `NOT EXISTS`; immune to `NOT IN` `NULL` traps. |
| "Self-referencing exclusion (e.g. leaf nodes)" | `.anti_join(Tbl.alias("c"), via=c.parent_id)` | Explicit alias prevents inner/outer table shadowing. |
| "Unindexed FK on target table" | `JoinLintError` unless `.allow_seq_scan(reason=...)` | Same FK index discipline as `.join()`. |

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 7 · Schema Guardrails & UniqueNulls](field_notes_schema_guardrails.md) | [9 · ASOF & k-NN Joins →](field_notes_asof_and_knn_joins.md) |
<!-- /dorm:nav -->
