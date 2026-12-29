"""Negative compile-fail type-checking suite verified by `ty`.

Every `# ty: ignore[...]` below is checked as *required* (`ty check --error unused-ignore-comment`).
If a type constraint ever regresses to accept an invalid expression, `ty` fails.
"""

from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.migrate import MigrationApp
from pgdorm.testing import RollbackTestDB
from tests.test_support.dorm import (
    BankTransfer,
    DoorEvent,
    Guest,
    KeycardIssue,
    Payment,
    Region,
    Room,
    Species,
    StageGuestFeed,
)


async def check_compile_fail_guardrails(
    pool: pgd.Pool,
    read_pool: pgt.ReadPool,
    read_tx: pgt.ReadTransaction,
    rb: RollbackTestDB,
) -> None:
    # 1. Mismatched ordering comparison operand type on Col[int]
    _bad_lt = Guest.guest_id < "not-an-int"  # ty: ignore[unsupported-operator]

    # 2. Mismatched Col[str].to(...) assignment value type
    _bad_to = Guest.first_name.to(123)  # ty: ignore[invalid-argument-type]

    # 3. Mismatched element type in Col[int].in_any(...)
    _bad_in = Guest.guest_id.in_any(["a", "b"])  # ty: ignore[invalid-argument-type]

    # 4. Mismatched arithmetic operand on Col[int]
    _bad_add = Guest.guest_id + "abc"  # ty: ignore[unsupported-operator]

    # 5. Wrong projected tuple type on Select.columns(...)
    _bad_proj: pgt.Select[tuple[str]] = pgd.select(Guest).columns(Guest.guest_id)  # ty: ignore[invalid-assignment]

    # 6. Write statement rejected by ReadPool
    await read_pool.all(pgd.delete(Guest).where(Guest.guest_id == 1))  # ty: ignore[invalid-argument-type]

    # 7. Write statement rejected by ReadTransaction
    g_row = Guest(first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    await read_tx.all(pgd.insert(Guest).values(g_row))  # ty: ignore[invalid-argument-type]

    # 8. Mismatched column value type in Patch.set(...)
    _bad_patch = pgd.Patch(Guest).set(Guest.first_name, 42)  # ty: ignore[invalid-argument-type]

    # 9. Non-boolean expression passed to Select.where(...)
    _bad_where = pgd.select(Guest).where(Guest.guest_id)  # ty: ignore[invalid-argument-type]

    # 10. Write BoundQuery rejected by ReadPool
    pq_del = pgd.prepare(pgd.delete(Guest).where(Guest.guest_id == pgd.param("gid", int)))
    await read_pool.all(pq_del.bind(1))  # ty: ignore[invalid-argument-type]

    # 11. Non-TypeForm runtime value rejected by PEP 747 pg.param(...)
    _bad_param = pgd.param("bad", 123)  # ty: ignore[invalid-type-form]

    # 12. Union ParamRef[int | None] preserves exact type (cannot bind to ParamRef[str])
    _bad_opt_param: pgt.ParamRef[str] = pgd.param("maybe_id", int | None)  # ty: ignore[invalid-assignment]
    # Writable CTEs cannot be passed to ReadQuery / ReadPool
    w_cte = pgd.cte("del_g", pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest.guest_id))
    _bad_read_with: pgt.ReadQuery[Guest] = pgd.with_(w_cte, query=pgd.select(Guest))  # ty: ignore[invalid-assignment]

    # 13. Anti-string guardrails: bare strings rejected by DDL constraints, enums, and migrate ops
    _bad_chk = pgd.Check("peanut_points >= 0")  # ty: ignore[invalid-argument-type]
    _bad_uq = pgd.Unique("email")  # ty: ignore[invalid-argument-type]
    _bad_idx_col = pgd.Index("email")  # ty: ignore[invalid-argument-type]
    _bad_idx_where = pgd.Index(Guest.email, where="email <> ''")  # ty: ignore[invalid-argument-type]
    _bad_part = pgd.PartitionBy.range("guest_id")  # ty: ignore[invalid-argument-type]
    _bad_fk_action = pgd.fk(Guest, on_delete="cascade")  # ty: ignore[invalid-argument-type]
    _bad_gen_type = pgd.Generated(Guest.peanut_points, Guest.first_name)  # ty: ignore[invalid-argument-type]

    # 14. Partition-key columns are required in __init__ and public_id is server-managed
    _bad_door = DoorEvent(  # ty: ignore[missing-argument]
        dormitory_id=1,
        room_id=1,
        badge_code="X",
        species_type_id=Species.SAVANNA,
        granted=True,
        weight_kg=100.0,
        tariff_eur=Decimal("10.00"),
    )
    _bad_keycard = KeycardIssue(  # ty: ignore[missing-argument]
        logged_by="ada",
        shift_code="S1",
        badge_code="B1",
    )
    _bad_pub_id = Guest(
        email="k@dorm.io",
        first_name="Kofi",
        last_name="Mensah",
        public_id=uuid4(),  # ty: ignore[unknown-argument]
    )

    # 15. Typo in cls.<col> inside @classmethod __constraints__ caught statically
    class _TypoTable(pgd.Table, schema="public"):
        _typo_table_id: pgd.Col[int] = pgd.pk()
        label: pgd.Col[str] = pgd.col()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Unique(cls.lable),)  # ty: ignore[missing-attribute]

    # 16. Owner-bound Assign[OwnerT] rejects cross-table & parent<-variant assignments statically
    _bad_upd_assign = pgd.update(Guest).set(Region.name.to("x"))  # ty: ignore[invalid-argument-type]
    _bad_sti_assign = pgd.update(Payment).set(BankTransfer.iban.to("DE89"))  # ty: ignore[invalid-argument-type]
    _bad_mrg_assign = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(StageGuestFeed.first_name.to(StageGuestFeed.first_name))  # ty: ignore[invalid-argument-type]
    )
    _bad_oc_assign = pgd.insert(Guest).on_conflict_do_update(
        Guest.email,
        assignments=Region.name.to("x"),  # ty: ignore[invalid-argument-type]
    )

    # 17. Setting[T] rejects unsupported value_type and wrong encode type statically
    _bad_setting = pgd.setting("app.bad", float)  # ty: ignore[invalid-argument-type]
    _s_int = pgd.setting("app.dorm_id", int)
    _bad_encode = _s_int.encode("42")  # ty: ignore[invalid-argument-type]

    # 18. Typed CTE[key] / LATERAL[key] rejects bare strings statically
    _c_g = pgd.cte("cg", pgd.select(Guest).columns(Guest.guest_id))
    _bad_cte_key = _c_g["guest_id"]  # ty: ignore[invalid-argument-type]

    # 19. ReadPool.explain and ReadPipeline reject write statements statically
    await read_pool.explain(pgd.delete(Guest).where(Guest.guest_id == 1))  # ty: ignore[invalid-argument-type]
    async with read_pool.pipeline() as rpipe:
        rpipe.add(pgd.delete(Guest).where(Guest.guest_id == 1))  # ty: ignore[invalid-argument-type]
        rpipe.scalar(pgd.insert(Guest).values(g_row).returning(Guest.guest_id))  # ty: ignore[invalid-argument-type]
        rpipe.insert(g_row)  # ty: ignore[missing-attribute]
        rpipe.update(1, pgd.Patch(Guest, peanut_points=1))  # ty: ignore[missing-attribute]

    # 20. Overloaded get / exists / keyed update enforce column value and owner table types
    _g_patch = pgd.Patch(Guest, peanut_points=1)
    _reg_row = Region(region_id=1, code="EU", name="Europe")
    await pool.get(Guest.email, 123)  # ty: ignore[no-matching-overload]
    await pool.exists(Guest.email, 123)  # ty: ignore[no-matching-overload]
    await pool.get(Guest, _reg_row)  # ty: ignore[no-matching-overload]
    await pool.exists(Guest, _reg_row)  # ty: ignore[no-matching-overload]
    dual_pool = pgd.DualPool(pool, pool)
    await dual_pool.get(Guest, _reg_row)  # ty: ignore[no-matching-overload]
    await dual_pool.exists(Guest, _reg_row)  # ty: ignore[no-matching-overload]
    async with read_pool.pipeline() as rpipe_pk:
        rpipe_pk.get(Guest, _reg_row)  # ty: ignore[no-matching-overload]
        rpipe_pk.exists(Guest, _reg_row)  # ty: ignore[no-matching-overload]
    await pool.update(123, _g_patch, by=Guest.email)  # ty: ignore[no-matching-overload]
    await pool.update("EU", _g_patch, by=Region.code)  # ty: ignore[no-matching-overload]
    await pool.update(_reg_row, _g_patch)  # ty: ignore[no-matching-overload]

    # 21. Non-bool columns rejected in boolean operators; missing Col/Expr attrs still rejected
    _bad_bool_and = Guest.guest_id & (DoorEvent.dormitory_id == 1)  # ty: ignore[unsupported-operator]
    _bad_bool_inv = ~Guest.guest_id  # ty: ignore[unsupported-operator]
    _bad_neg_str = -Guest.first_name  # ty: ignore[unsupported-operator]
    _bad_neg_bool = -Guest.reinforced_floor  # ty: ignore[unsupported-operator]
    _bad_fdiv_str = Guest.first_name // 2  # ty: ignore[unsupported-operator]
    _bad_fdiv_bool = Guest.reinforced_floor // 2  # ty: ignore[unsupported-operator]
    _bad_rows_td = pgd.fn.rows_between((timedelta(minutes=5), pgd.enums.FrameOffsetDir.PRECEDING))  # ty: ignore[invalid-argument-type]
    _bad_col_in = Guest.first_name.in_(["Kofi"])  # ty: ignore[invalid-attribute-access]
    _bad_expr_in = (Guest.guest_id == 1).is_in([True])  # ty: ignore[invalid-attribute-access]
    _bad_col_typo = Guest.first_name.nonexistent_attr  # ty: ignore[invalid-attribute-access]

    # 22. Declarative RBAC & RLS enforce strict enums and typed boolean predicates statically
    _bad_pol_cmd = pgd.Policy("bad_cmd", cmd="SELECT", using=DoorEvent.granted)  # ty: ignore[invalid-argument-type]
    _bad_pol_sql = pgd.Policy("bad_sql", using="granted = true")  # ty: ignore[invalid-argument-type]
    _bad_pol_col = pgd.Policy("bad_col", using=Guest.guest_id)  # ty: ignore[invalid-argument-type]
    _bad_grant_priv = pgd.Grant.schema("dorm", privileges=("USAGE",))  # ty: ignore[invalid-argument-type]

    # 23. Runtime role switching rejects raw strings and ScopedReadPool rejects writes statically
    _app_role = pgd.Role("app_user")
    pool.transaction(role="app_user")  # ty: ignore[invalid-argument-type]
    read_pool.read_transaction(role="app_user")  # ty: ignore[invalid-argument-type]
    pool.as_role("app_user")  # ty: ignore[invalid-argument-type]
    read_pool.as_role("app_user")  # ty: ignore[invalid-argument-type]
    scoped_ro = read_pool.as_role(_app_role)
    scoped_rw = pool.as_role(_app_role)
    await scoped_ro.all(pgd.delete(Guest).where(Guest.guest_id == 1))  # ty: ignore[invalid-argument-type]
    await scoped_ro.json_one_or_none(pgd.delete(Guest).where(Guest.guest_id == 1))  # ty: ignore[invalid-argument-type]
    await scoped_ro.insert(g_row)  # ty: ignore[missing-attribute]
    await scoped_ro.execute(pgd.delete(Guest).where(Guest.guest_id == 1))  # ty: ignore[missing-attribute]
    scoped_ro.transaction()  # ty: ignore[missing-attribute]
    scoped_ro.as_role(_app_role)  # ty: ignore[missing-attribute]
    scoped_rw.as_role(_app_role)  # ty: ignore[missing-attribute]

    # 24. Array mutation methods enforce array receiver and matching element type
    _bad_arr_elem = Room.amenities.array_append(123)  # ty: ignore[invalid-argument-type]
    _bad_arr_pre = Room.amenities.array_prepend(123)  # ty: ignore[invalid-argument-type]
    _bad_arr_cat_str = Room.amenities.array_cat("oops")  # ty: ignore[no-matching-overload]
    _bad_arr_cat_int = Room.amenities.array_cat([123])  # ty: ignore[no-matching-overload]
    _bad_arr_rem = Room.amenities.array_remove(123)  # ty: ignore[no-matching-overload]
    _bad_arr_rep = Room.amenities.array_replace("a", 123)  # ty: ignore[no-matching-overload]
    _bad_arr_recv = Guest.first_name.array_append("x")  # ty: ignore[invalid-argument-type]

    # 25. PEP 750 template helpers reject bare strings and non-string receivers
    _bad_tpl_concat = pgd.fn.concat_template("raw")  # ty: ignore[invalid-argument-type]
    _bad_tpl_like = Guest.email.like_template("%raw%")  # ty: ignore[invalid-argument-type]
    _bad_tpl_ilike = Guest.email.ilike_template("%raw%")  # ty: ignore[invalid-argument-type]
    _bad_tpl_recv = Guest.guest_id.like_template(t"1%")  # ty: ignore[invalid-argument-type]

    # 26. Tightened aggregate, scalar subquery, param, and cast overloads reject weak fallbacks
    _bad_sum_str = pgd.fn.sum(Guest.first_name)  # ty: ignore[no-matching-overload]
    _bad_subquery_tbl = pgd.subquery(pgd.select(Guest))  # ty: ignore[invalid-argument-type]
    _bad_subquery_multi = pgd.subquery(pgd.select(Guest).columns(Guest.guest_id, Guest.email))  # ty: ignore[invalid-argument-type]
    _bad_param_untyped = pgd.param("x")  # ty: ignore[missing-argument]
    _bad_cast_str = pgd.cast(Guest.guest_id, "text")  # ty: ignore[unresolved-reference]
    _bad_expr_cast_str = Guest.guest_id.cast("text")  # ty: ignore[unresolved-reference]

    # 27. Executable.__getattr__(Never) typo hole closed; strict Expr/cond/RollbackTestDB checks
    _bad_exec_compile = pgd.select(Guest).compile()  # ty: ignore[invalid-attribute-access]
    _bad_exec_typo = pgd.select(Guest).nonexistent_method()  # ty: ignore[invalid-attribute-access]
    _bad_del_typo = pgd.delete(Guest).bogus_attr  # ty: ignore[invalid-attribute-access]
    _bad_like_arg = Guest.first_name.like(123)  # ty: ignore[invalid-argument-type]
    _bad_like_recv = Guest.guest_id.like("abc")  # ty: ignore[invalid-argument-type]
    _bad_between = Guest.guest_id.between("a", "z")  # ty: ignore[no-matching-overload]
    _bad_distinct = Guest.guest_id.is_distinct_from("abc")  # ty: ignore[no-matching-overload]
    _bad_coalesce: pgd.Expr[int] = pgd.fn.coalesce(Guest.guest_id, "fallback")  # ty: ignore[invalid-assignment]
    _bad_case: pgd.Expr[str] = pgd.case((Guest.guest_id == 1, "a"), else_=42)  # ty: ignore[invalid-assignment]
    _bad_nullif: pgd.Expr[int | None] = pgd.fn.nullif(Guest.guest_id, "abc")  # ty: ignore[invalid-assignment]
    _bad_greatest: pgd.Expr[int] = pgd.fn.greatest(Guest.guest_id, "abc")  # ty: ignore[invalid-assignment]
    await rb.scalar(pgd.select(Guest).columns(Guest.guest_id, Guest.email))  # ty: ignore[invalid-argument-type]
    await rb.update(_reg_row, _g_patch)  # ty: ignore[no-matching-overload]
    await rb.get(Guest.email, 123)  # ty: ignore[no-matching-overload]
    _bad_inc_bare = pgd.select(Region).include(Room)  # ty: ignore[invalid-argument-type]
    _bad_inc_child = pgd.include(Region).include(Room)  # ty: ignore[invalid-argument-type]

    # 28. pgd.Shape is NOT a Table: typos, instantiation, Registry, DDL, MigrationApp, and DML fail
    class StatsShape(pgd.Shape):
        grp: pgd.Col[str]
        n: pgd.Col[int]
        top: pgd.Col[int | None]

    _bad_shape_col = StatsShape.nn  # ty: ignore[missing-attribute]
    _bad_shape_inst = StatsShape()  # ty: ignore[missing-argument]
    _bad_shape_reg = pgd.Registry(StatsShape)  # ty: ignore[invalid-argument-type]
    await pool.create_all(StatsShape)  # ty: ignore[invalid-argument-type]
    _bad_shape_mig = MigrationApp(tables=StatsShape, schema="desk")  # ty: ignore[invalid-argument-type]
    _bad_shape_ins = pgd.insert(StatsShape)  # ty: ignore[no-matching-overload]
    _bad_shape_upd = pgd.update(StatsShape)  # ty: ignore[invalid-argument-type]
    _bad_shape_del = pgd.delete(StatsShape)  # ty: ignore[invalid-argument-type]


def check_domain_operator_receiver_errors() -> None:
    """Every domain operator on Expr[T] enforces its receiver type under ty, basedpyright, mypy."""
    _bad_is_true = Guest.guest_id.is_true()  # ty: ignore[invalid-argument-type]
    _bad_is_not_true = Guest.guest_id.is_not_true()  # ty: ignore[invalid-argument-type]
    _bad_is_false = Guest.first_name.is_false()  # ty: ignore[invalid-argument-type]
    _bad_is_not_false = Guest.first_name.is_not_false()  # ty: ignore[invalid-argument-type]
    _bad_like = Guest.guest_id.like("a%")  # ty: ignore[invalid-argument-type]
    _bad_not_like = Guest.guest_id.not_like("a%")  # ty: ignore[invalid-argument-type]
    _bad_ilike = Guest.guest_id.ilike("a%")  # ty: ignore[invalid-argument-type]
    _bad_not_ilike = Guest.guest_id.not_ilike("a%")  # ty: ignore[invalid-argument-type]
    _bad_regex = Guest.guest_id.regex("^a")  # ty: ignore[invalid-argument-type]
    _bad_not_regex = Guest.guest_id.not_regex("^a")  # ty: ignore[invalid-argument-type]
    _bad_iregex = Guest.guest_id.iregex("^a")  # ty: ignore[invalid-argument-type]
    _bad_not_iregex = Guest.guest_id.not_iregex("^a")  # ty: ignore[invalid-argument-type]
    _bad_startswith = Guest.guest_id.startswith("a")  # ty: ignore[invalid-argument-type]
    _bad_endswith = Guest.guest_id.endswith("z")  # ty: ignore[invalid-argument-type]
    _bad_like_tmpl = Guest.guest_id.like_template(t"1%")  # ty: ignore[invalid-argument-type]
    _bad_ilike_tmpl = Guest.guest_id.ilike_template(t"1%")  # ty: ignore[invalid-argument-type]
    _bad_concat = Guest.guest_id.concat("x")  # ty: ignore[invalid-argument-type]
    _bad_collate = Guest.guest_id.collate("C")  # ty: ignore[no-matching-overload]
    _bad_at_tz_str = Guest.first_name.at_time_zone("UTC")  # ty: ignore[no-matching-overload]
    _bad_at_tz_int = Guest.guest_id.at_time_zone("UTC")  # ty: ignore[no-matching-overload]
    _bad_contains_int = Guest.guest_id.contains("x")  # ty: ignore[no-matching-overload]
    _bad_contained_by_int = Guest.guest_id.contained_by([1])  # ty: ignore[no-matching-overload]
    _bad_contained_by_str = Guest.first_name.contained_by(["a"])  # ty: ignore[no-matching-overload]
    _bad_overlaps_int = Guest.guest_id.overlaps(Guest.guest_id)  # ty: ignore[no-matching-overload]
    _bad_overlaps_str = Guest.first_name.overlaps(["a"])  # ty: ignore[no-matching-overload]
    _bad_ts_match = Guest.guest_id.ts_match(Guest.first_name)  # ty: ignore[invalid-argument-type]
    _bad_ltree_anc = Guest.guest_id.ltree_ancestor_of("a.b")  # ty: ignore[invalid-argument-type]
    _bad_ltree_desc = Guest.guest_id.ltree_descendant_of("a.b")  # ty: ignore[invalid-argument-type]
    _bad_ltree_match = Guest.guest_id.ltree_match("a.*")  # ty: ignore[invalid-argument-type]
    _bad_ltree_cat = Guest.guest_id.ltree_concat("b")  # ty: ignore[invalid-argument-type]
    _bad_inet_cb_int = Guest.guest_id.inet_contained_by("10.0.0.0/8")  # ty: ignore[invalid-argument-type]
    _bad_inet_cbe_int = Guest.guest_id.inet_contained_by_or_eq("10.0.0.0/8")  # ty: ignore[invalid-argument-type]
    _bad_inet_c_int = Guest.guest_id.inet_contains("10.0.0.0/8")  # ty: ignore[invalid-argument-type]
    _bad_inet_ce_int = Guest.guest_id.inet_contains_or_eq("10.0.0.0/8")  # ty: ignore[invalid-argument-type]
    _bad_inet_c_str = Guest.first_name.inet_contains("10.0.0.0/8")  # ty: ignore[invalid-argument-type]
    _bad_arr_app = Guest.guest_id.array_append(1)  # ty: ignore[invalid-argument-type]
    _bad_arr_pre = Guest.guest_id.array_prepend(1)  # ty: ignore[invalid-argument-type]
    _bad_arr_cat = Guest.guest_id.array_cat([1])  # ty: ignore[no-matching-overload]
    _bad_arr_rem = Guest.guest_id.array_remove(1)  # ty: ignore[no-matching-overload]
    _bad_arr_rep = Guest.guest_id.array_replace(1, 2)  # ty: ignore[no-matching-overload]
    _bad_arr_get = Guest.guest_id.array_get(1)  # ty: ignore[invalid-argument-type]
    _bad_arr_slice = Guest.guest_id.array_slice(1, 2)  # ty: ignore[invalid-argument-type]
    _bad_arr_idx = Guest.guest_id[1]  # ty: ignore[invalid-argument-type]
