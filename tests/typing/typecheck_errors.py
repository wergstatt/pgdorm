"""Negative compile-fail type-checking suite verified by BOTH `ty` and `mypy --strict`.

Every `# type: ignore[...]` and `# ty: ignore[...]` below is checked as *required*
(`warn_unused_ignores = true` in mypy; `ty check --error unused-ignore-comment` in ty).
If a type constraint ever regresses to accept an invalid expression, both checkers fail.
"""

import pgdorm as pg
import pgdorm.migrate as pgm
from tests.test_support.dorm import Guest


async def check_compile_fail_guardrails(
    read_pool: pg.ReadPool,
    read_tx: pg.ReadTransaction,
) -> None:
    # 1. Mismatched ordering comparison operand type on Col[int]
    _bad_lt = Guest.guest_id < "not-an-int"  # type: ignore[operator]  # ty: ignore[unsupported-operator]

    # 2. Mismatched Col[str].to(...) assignment value type
    _bad_to = Guest.first_name.to(123)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    # 3. Mismatched element type in Col[int].in_any(...)
    _bad_in = Guest.guest_id.in_any(["a", "b"])  # type: ignore[list-item]  # ty: ignore[invalid-argument-type]

    # 4. Mismatched arithmetic operand on Col[int]
    _bad_add = Guest.guest_id + "abc"  # type: ignore[operator]  # ty: ignore[unsupported-operator]

    # 5. Wrong projected tuple type on Select.columns(...)
    _bad_proj: pg.Select[tuple[str]] = pg.select(Guest).columns(Guest.guest_id)  # type: ignore[assignment]  # ty: ignore[invalid-assignment]

    # 6. Write statement rejected by ReadPool
    await read_pool.all(pg.delete(Guest).where(Guest.guest_id == 1))  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    # 7. Write statement rejected by ReadTransaction
    g_row = Guest(first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    await read_tx.all(pg.insert(Guest).values(g_row))  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    # 8. Mismatched column value type in Patch.set(...)
    _bad_patch = pg.Patch(Guest).set(Guest.first_name, 42)  # type: ignore[misc]  # ty: ignore[no-matching-overload]

    # 9. Non-boolean expression passed to Select.where(...)
    _bad_where = pg.select(Guest).where(Guest.guest_id)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    # 10. Write BoundQuery rejected by ReadPool
    pq_del = pg.prepare(pg.delete(Guest).where(Guest.guest_id == pg.param("gid", int)))
    await read_pool.all(pq_del.bind(1))  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    # 11. Non-TypeForm runtime value rejected by PEP 747 pg.param(...)
    _bad_param = pg.param("bad", 123)  # type: ignore[call-overload]  # ty: ignore[invalid-type-form]

    # 12. Union ParamRef[int | None] preserves exact type (cannot bind to ParamRef[str])
    _bad_opt_param: pg.ParamRef[str] = pg.param("maybe_id", int | None)  # type: ignore[arg-type]  # ty: ignore[invalid-assignment]
    # Writable CTEs cannot be passed to ReadQuery / ReadPool
    w_cte = pg.cte("del_g", pg.delete(Guest).where(Guest.guest_id == 1).returning(Guest.guest_id))
    _bad_read_with: pg.ReadQuery[Guest] = pg.with_(w_cte, query=pg.select(Guest))  # type: ignore[assignment]  # ty: ignore[invalid-assignment]

    # 13. Anti-string guardrails: bare strings rejected by DDL constraints, enums, and migrate ops
    _bad_chk = pg.Check("peanut_points >= 0")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    _bad_uq = pg.Unique("email")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    _bad_idx_col = pg.Index("email")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    _bad_idx_where = pg.Index(Guest.email, where="email <> ''")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    _bad_part = pg.PartitionBy.range("guest_id")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    _bad_fk_action = pg.fk(Guest, on_delete="cascade")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    _bad_gen_type = pg.Generated(Guest.peanut_points, Guest.first_name)  # type: ignore[misc]  # ty: ignore[invalid-argument-type]
    _bad_pgm_chk = pgm.add_check(Guest, "peanut_points >= 0")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    _bad_pgm_pol = pgm.create_policy(Guest, name="p", using="true")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    _empty_snap = pgm.SchemaSnapshot(schema="public", tables={})
    _bad_scaf_mode = pgm.scaffold_models(_empty_snap, mode="bind")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    # 14. Typo in cls.<col> inside @classmethod __constraints__ caught statically
    class _TypoTable(pg.Table):
        _typo_table_id: pg.Col[int] = pg.pk(default=pg.identity())
        label: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Unique(cls.lable),)  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
