import pytest

import pgdorm as pgd
from pgdorm.query._internal import compile_statement, hydration_target
from tests.test_support.dorm import DoorEvent, Guest


def test_insert_from_select_variants_and_validations() -> None:
    src = (
        pgd.select(DoorEvent)
        .columns(DoorEvent.badge_code, DoorEvent.badge_code, DoorEvent.badge_code)
        .where(DoorEvent.door_event_id > 0)
    )

    # Default columns skip identity and generated columns
    q_def = pgd.compile(pgd.insert(Guest).from_select(src))
    assert q_def.sql.startswith("INSERT INTO desk.guest (")
    assert "guest_id" not in q_def.sql.splitlines()[0]
    assert "full_name" not in q_def.sql.splitlines()[0]
    assert "SELECT badge_code, badge_code, badge_code\nFROM security.door_event" in q_def.sql

    # Explicit columns + ON CONFLICT DO UPDATE (by_name & explicit where) + RETURNING + tag
    stmt_upsert = (
        pgd.insert(Guest)
        .from_select(src, columns=[Guest.email, Guest.first_name, Guest.last_name])
        .on_conflict_do_update(
            Guest.email,
            by_name=True,
            where=Guest.peanut_points < 100,
        )
        .returning(Guest)
        .tag("target.sync")
    )
    q_up = pgd.compile(stmt_upsert)
    assert "ON CONFLICT (email) DO UPDATE SET" in q_up.sql
    assert "WHERE guest.peanut_points < $2" in q_up.sql
    assert "RETURNING " in q_up.sql
    assert "full_name" in q_up.sql.split("RETURNING ")[1]
    assert q_up.sql.endswith("\n/* op:target.sync */")
    assert hydration_target(stmt_upsert) is Guest

    # SetOp and WithQuery sources
    set_src = pgd.union_all(src, src)
    q_set = pgd.compile(pgd.insert(Guest).from_select(set_src).on_conflict_do_nothing())
    assert "UNION ALL" in q_set.sql
    assert "ON CONFLICT DO NOTHING" in q_set.sql

    c = pgd.cte(
        "pending",
        pgd.select(DoorEvent)
        .columns(DoorEvent.badge_code, DoorEvent.room_id, DoorEvent.dormitory_id)
        .where(DoorEvent.door_event_id > 0),
    )
    with_src = pgd.with_(
        c,
        query=pgd.select(c).columns(
            c[DoorEvent.badge_code], c[DoorEvent.room_id], c[DoorEvent.dormitory_id]
        ),
    )
    q_with = pgd.compile(
        pgd.insert(Guest)
        .from_select(with_src, columns=[Guest.email, Guest.first_name, Guest.last_name])
        .returning(Guest.guest_id)
    )
    assert q_with.sql.startswith(
        "INSERT INTO desk.guest (email, first_name, last_name)\nWITH pending AS"
    )
    assert q_with.sql.count("pending AS") == 1
    assert "RETURNING guest_id" in q_with.sql

    # Validation errors
    with pytest.raises(pgd.errors.QueryBuildError, match="Cannot combine"):
        pgd.insert(Guest).values(
            Guest(email="a@dorm.pt", first_name="A", last_name="B")
        ).from_select(src)
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one column"):
        pgd.insert(Guest).from_select(src, columns=[])
    with pytest.raises(pgd.errors.QueryBuildError, match="does not belong"):
        pgd.insert(Guest).from_select(src, columns=[DoorEvent.badge_code])
    with pytest.raises(pgd.errors.QueryBuildError, match="generated column"):
        pgd.insert(Guest).from_select(src, columns=[Guest.full_name])
    with pytest.raises(pgd.errors.QueryBuildError, match="Duplicate target column"):
        pgd.insert(Guest).from_select(src, columns=[Guest.email, Guest.email])


@pytest.mark.negative_guardrail
def test_insert_from_select_rejects_identity_only_table() -> None:
    class IdentityOnly(pgd.Table, schema="public"):
        identity_only_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.errors.QueryBuildError, match="no writable columns"):
        pgd.insert(IdentityOnly).from_select(pgd.select(DoorEvent).columns(DoorEvent.door_event_id))


def test_multi_column_join_cte_and_validation() -> None:
    counts = pgd.cte(
        "counts",
        pgd.select(DoorEvent)
        .columns(DoorEvent.badge_code, DoorEvent.room_id, pgd.fn.count().alias("n"))
        .group_by(DoorEvent.badge_code, DoorEvent.room_id),
    )

    # Tuple pair form
    q_tuple = pgd.compile(
        pgd.with_(
            counts,
            query=pgd.select(DoorEvent).join_cte(
                counts,
                (DoorEvent.badge_code, DoorEvent.room_id),
                (counts[DoorEvent.badge_code], "room_id"),
            ),
        )
    )
    assert (
        "JOIN counts ON door_event.badge_code = counts.badge_code "
        "AND door_event.room_id = counts.room_id"
    ) in q_tuple.sql

    # Explicit on=[...] form with LEFT JOIN
    q_on = pgd.compile(
        pgd.with_(
            counts,
            query=pgd.select(DoorEvent).join_cte(
                counts,
                on=[
                    (DoorEvent.badge_code, counts[DoorEvent.badge_code]),
                    (DoorEvent.room_id, "room_id"),
                ],
                kind=pgd.enums.JoinKind.LEFT,
            ),
        )
    )
    assert (
        "LEFT JOIN counts ON door_event.badge_code = counts.badge_code "
        "AND door_event.room_id = counts.room_id"
    ) in q_on.sql

    # Error cases
    q_src = pgd.select(DoorEvent)
    with pytest.raises(pgd.errors.QueryBuildError, match="not both"):
        q_src.join_cte(
            counts,
            DoorEvent.badge_code,
            "badge_code",
            on=[(DoorEvent.badge_code, "badge_code")],
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one column pair"):
        pgd.select(DoorEvent).join_cte(counts, on=[])
    with pytest.raises(TypeError, match=r"Select\.join_cte\(on=\.\.\.\)"):
        pgd.select(DoorEvent).join_cte(counts, on="bad_str")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"Select\.join_cte\(on=\.\.\.\)"):
        pgd.select(DoorEvent).join_cte(counts, on=b"bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="requires"):
        pgd.select(DoorEvent).join_cte(counts)
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty and equal"):
        pgd.select(DoorEvent).join_cte(
            counts, (DoorEvent.badge_code,), (counts[DoorEvent.badge_code], "room_id")
        )
    with pytest.raises(TypeError, match="Unsupported right join column"):
        pgd.select(DoorEvent).join_cte(counts, DoorEvent.badge_code, "")

    # Unified join-key conventions: join_cte(on=BoolPredicate), CROSS, and Select.join(cte)
    q_pred = pgd.compile(
        pgd.with_(
            counts,
            query=pgd.select(DoorEvent).join_cte(
                counts,
                on=(DoorEvent.badge_code == counts[DoorEvent.badge_code])
                & (DoorEvent.room_id == counts[DoorEvent.room_id]),
                kind=pgd.enums.JoinKind.LEFT,
            ),
        )
    )
    assert "LEFT JOIN counts ON" in q_pred.sql
    assert "door_event.badge_code = counts.badge_code" in q_pred.sql

    q_cross_cte = pgd.compile(
        pgd.with_(
            counts,
            query=pgd.select(DoorEvent).join_cte(counts, kind=pgd.enums.JoinKind.CROSS),
        )
    )
    assert "CROSS JOIN counts" in q_cross_cte.sql

    q_join_cte_direct = pgd.compile(
        pgd.select(DoorEvent).join(
            counts,
            on=DoorEvent.badge_code == counts[DoorEvent.badge_code],
        )
    )
    assert "JOIN counts ON door_event.badge_code = counts.badge_code" in q_join_cte_direct.sql

    q_left_cte_direct = pgd.compile(
        pgd.select(DoorEvent).left_join(
            counts,
            on=DoorEvent.badge_code == counts[DoorEvent.badge_code],
        )
    )
    assert "LEFT JOIN counts ON door_event.badge_code = counts.badge_code" in q_left_cte_direct.sql

    q_cross_direct = pgd.compile(pgd.select(DoorEvent).join(counts, kind=pgd.enums.JoinKind.CROSS))
    assert "CROSS JOIN counts" in q_cross_direct.sql

    u_src = pgd.unnest(code=["A", "B"])
    with pytest.raises(pgd.errors.QueryBuildError, match="CROSS JOIN cannot specify on="):
        pgd.select(DoorEvent).join(
            u_src, kind=pgd.enums.JoinKind.CROSS, on=DoorEvent.badge_code == u_src.code
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="CROSS JOIN cannot specify on="):
        pgd.select(DoorEvent).join(
            counts,
            kind=pgd.enums.JoinKind.CROSS,
            on=DoorEvent.badge_code == counts[DoorEvent.badge_code],
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="CROSS JOIN cannot specify"):
        pgd.select(DoorEvent).join_cte(
            counts,
            kind=pgd.enums.JoinKind.CROSS,
            on=DoorEvent.badge_code == counts[DoorEvent.badge_code],
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="not both"):
        pgd.select(DoorEvent).join_cte(
            counts,
            DoorEvent.badge_code,
            counts[DoorEvent.badge_code],
            on=DoorEvent.badge_code == counts[DoorEvent.badge_code],
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="does not support via= or require_using="):
        pgd.select(DoorEvent).join(counts, via=DoorEvent.room_id)
    with pytest.raises(TypeError, match="table-less Select"):
        pgd.select_expr(pgd.lit(1)).join(counts, kind=pgd.enums.JoinKind.CROSS)
    with pytest.raises(TypeError, match="float seconds or timedelta"):
        pgd.select(DoorEvent).timeout(True)


def test_eight_column_select_and_server_json_wrapping() -> None:
    q8 = pgd.select(DoorEvent).columns(
        DoorEvent.door_event_id,
        DoorEvent.scanned_at,
        DoorEvent.dormitory_id,
        DoorEvent.room_id,
        DoorEvent.badge_code,
        DoorEvent.species_type_id,
        DoorEvent.granted,
        DoorEvent.weight_kg,
    )
    compiled = compile_statement(q8.tag("items.list"))
    wrapped_arr = compiled.wrap_server_json(False)
    assert wrapped_arr.sql.startswith(
        "SELECT coalesce(json_agg(row_to_json(_pgdorm_j)), '[]'::json)\nFROM ("
    )
    assert wrapped_arr.sql.endswith("\n/* op:items.list */")

    wrapped_one = compiled.wrap_server_json(True)
    assert wrapped_one.sql.startswith("SELECT row_to_json(_pgdorm_j)\nFROM (")

    # DML without RETURNING fails wrap_server_json
    del_q = compile_statement(pgd.delete(DoorEvent).where(DoorEvent.door_event_id == 0))
    with pytest.raises(ValueError, match="returning"):
        del_q.wrap_server_json(False)


def test_cte_hoist_recursive_direct_and_unnest_all_cols() -> None:
    from tests.test_support.dorm import Dormitory

    # Unbound recursive CTE inside explicit with_() hoists it and visits recursive_step.
    base_q = pgd.select(Dormitory).columns(Dormitory.dormitory_id)
    rec = pgd.recursive_cte(
        "dorm_tree", base_q, lambda self: pgd.select(self).columns(self[Dormitory.dormitory_id])
    )
    other = pgd.cte("other_dorms", pgd.select(Dormitory).columns(Dormitory.dormitory_id))
    composed = pgd.with_(other, query=pgd.select(rec).columns(rec[Dormitory.dormitory_id]))
    sql = pgd.compile(composed).sql
    assert "dorm_tree" in sql
    assert "other_dorms" in sql

    # pg.select(pg.unnest(...)) without .columns(...) projects all unnest columns.
    u_sql = pgd.compile(pgd.select(pgd.unnest(n=[1, 2]))).sql
    assert ".n" in u_sql


def test_nested_with_query_does_not_duplicate_locally_bound_ctes() -> None:
    a = pgd.select(Guest).columns(Guest.guest_id).where(Guest.guest_id == 1)
    b = pgd.select(Guest).columns(Guest.guest_id).where(Guest.guest_id == 2)
    cte_a = pgd.cte("cte_a", a)
    wq = pgd.with_(cte_a, query=pgd.select(cte_a).columns(cte_a.col("guest_id", int)))

    # SetOp arm with inner WithQuery emits cte_a only once (inside the arm)
    union_sql = pgd.compile(pgd.union(wq, b)).sql
    assert union_sql.count("cte_a AS") == 1
    assert union_sql.startswith("(WITH cte_a AS")

    # Outer unbound CTE referenced inside a nested WithQuery is still hoisted once
    outer_cte = pgd.cte("outer_c", a)
    inner_cte = pgd.cte(
        "inner_c", pgd.select(outer_cte).columns(outer_cte.col("guest_id", int))
    )
    nested_wq = pgd.with_(
        inner_cte, query=pgd.select(inner_cte).columns(inner_cte.col("guest_id", int))
    )
    hoisted_sql = pgd.compile(pgd.union(nested_wq, b)).sql
    assert hoisted_sql.startswith("WITH outer_c AS")
    assert hoisted_sql.count("outer_c AS") == 1
    assert hoisted_sql.count("inner_c AS") == 1

    # Nested WithQuery with a RecursiveCte keeps the recursive CTE scoped locally
    rec = pgd.recursive_cte(
        "rec_c",
        a,
        lambda self: pgd.select(self).columns(self.col("guest_id", int)).where(pgd.lit(False)),
    )
    rec_wq = pgd.with_(rec, query=pgd.select(rec).columns(rec.col("guest_id", int)))
    rec_sql = pgd.compile(pgd.union(rec_wq, b)).sql
    assert rec_sql.count("rec_c AS") == 1
    assert rec_sql.startswith("(WITH RECURSIVE rec_c AS")
