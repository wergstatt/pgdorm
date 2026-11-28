# Chapter 2 — Partial Updates & Guardrails

<!-- dorm:hero -->
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *00:40. Pip, a Bornean pygmy elephant, has been at the kiosk for eleven minutes.*
>
> **🐘 Pip (happy):** I'd like the newsletter, please! Just the newsletter. Don't touch anything else, I like my phone number.
>
> **🐼 Panda (smug):** Easy. Take the whole form, `UPDATE` every column. Empty fields become `NULL`. Clean!
>
> **🐘 Pip (worried):** …why did I stop getting text messages?

## The mission

The front desk receives **partial** changes all night: one guest opts into marketing, another removes a phone number, a third earns loyalty points at two desks at once. Maya needs updates that:

1. change only the fields that were actually sent,
2. can deliberately set a field to "nothing" (`NULL`) when that's the intent,
3. never lose points when two desks write at the same time,
4. never let a tired intern delete every room in the building.

> [!WARNING]
> **🐼 The Panda's plan**
>
> "Read the guest, change the fields in Python, write the whole row back. For points: read the balance, add 1,250, write it back."
>
> Three bugs in one plan. Omitted form fields overwrite real data with `NULL`. Two desks crediting points at the same moment both read `0` and both write `1250`, so one credit vanishes. And nothing stops `DELETE FROM room` from running without a `WHERE`.

## 1. Updates that only touch what you sent

pgdorm gives every field **three states**, which is exactly what an HTTP `PATCH` needs:

| You pass | pgdorm does |
| :--- | :--- |
| `pg.UNSET` (the default) | Leaves the column out of the `UPDATE` entirely. |
| `None` | Writes SQL `NULL` on purpose. |
| A value | Overwrites the column. |

<!-- dorm:code patch_and_returning#patch_guest -->
<!-- /dorm:code -->

Here it is in action. Pip opts in, and her phone number survives. Later she asks to remove the phone number, and only that changes:

<!-- dorm:code patch_and_returning#run -->
<!-- /dorm:code -->

**What just happened**

- `patch_guest(pool, pip.guest_id, marketing_opt_in=True)` left `phone` and `country` as `pg.UNSET`, so the generated `UPDATE` only contains `"marketing_opt_in" = $1`. Check the SQL at the end of the chapter.
- `phone=None` is not the same as "not sent". It produced `"phone" = $1` with `NULL` as the value, exactly as intended.
- The type hints (`str | pg.UnsetType | None`) make the three states visible in your editor, and type checkers enforce them.

## 2. Arithmetic on the server, old and new values in one trip

Loyalty points are where lost updates hide. Instead of reading the balance into Python, Maya lets PostgreSQL do the addition, and asks for the value **before and after** in the same statement:

<!-- dorm:code patch_and_returning#credit_points -->
<!-- /dorm:code -->

**What just happened**

- `Guest.peanut_points + 1_250` is an expression, not a Python number. It compiles to `SET "peanut_points" = "peanut_points" + $1`, so PostgreSQL applies it atomically under the row lock. Two desks can run this at once and both credits land.
- `pg.old(...)` and `pg.new(...)` use **`RETURNING OLD/NEW`, new in PostgreSQL 18**. You get the before and after values of the same row, in the same round trip (`1 RTT`, measured by `pool.trace()`).

## 3. Typed errors and a refusal to delete everything

Constraints are the database's way of saying no. pgdorm turns each "no" into a specific Python exception that carries the constraint's name, so you never parse error strings:

<!-- dorm:code patch_and_returning#reject_bad_writes -->
<!-- /dorm:code -->

**What just happened**

- Room `101` already exists in Lisbon, so `UNIQUE (dormitory_id, number)` fires and you catch `pg.UniqueViolationError` with `err.constraint == "room_dormitory_id_number_key"`.
- Twenty guests in one room breaks `CHECK (max_guests BETWEEN 1 AND 8)`, raised as `pg.CheckViolationError`.
- A room in dormitory `-1` has no parent, so the foreign key raises `pg.ForeignKeyViolationError`.
- `pg.delete(Room)` with **no `.where(...)`** never reaches the network: `pg.compile(...)` raises `pg.UnsafeDmlError` immediately.

> [!TIP]
> **💡 When you really do mean every row**
>
> Say so, with a reason: `pg.delete(Room).allow_full_table(reason="nightly reset of the demo database")`. The reason string ends up in code review, where it belongs.

> [!TIP]
> **🦀 Ferris' basement: why RETURNING OLD/NEW matters**
>
> Before PostgreSQL 18, getting the previous value of an updated row meant either a second `SELECT … FOR UPDATE` round trip before the update, or a self-joining CTE trick. `RETURNING old.col, new.col` does it natively. pgdorm treats PostgreSQL 18 as its baseline, so it can use syntax like this everywhere; newer PostgreSQL 19 features are checked against the server's version before they're ever sent.

## What PostgreSQL actually received

<!-- dorm:wire patch_and_returning -->
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Sent partial updates with `pg.UNSET`, and deliberate `NULL`s with `None`
> - [x] Did arithmetic on the server instead of read-modify-write in Python
> - [x] Read before and after values with PostgreSQL 18 `RETURNING OLD/NEW`
> - [x] Caught constraint violations as typed exceptions
> - [x] Watched pgdorm refuse a `DELETE` without `WHERE`

> [!TIP]
> **🧪 Try it yourself**
>
> In `reject_bad_writes`, swap `pg.delete(Room)` for `pg.update(Room).set(out_of_service=True)`. Does pgdorm treat a full-table `UPDATE` like a full-table `DELETE`?

<!-- dorm:dives -->
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"FERRY DOCKED. Herd of forty walking up the hill. Twelve rooms still not in the system. 01:00 SHARP."*

<!-- dorm:nav -->
<!-- /dorm:nav -->
