from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.relations.composite.schema import Member, Order, OrderItem, Task, Tenant, UnindexedNote


async def test_pg15_composite_fk_set_null_column_list(pg_db: TestDB) -> None:
    await pg_db.create_all(Tenant, Member, Task)

    t = await pg_db.one(pg.insert(Tenant).values(Tenant(slug="acme")).returning(Tenant))
    alice = await pg_db.one(
        pg.insert(Member).values(Member(tenant_id=t.tenant_id, name="Alice")).returning(Member)
    )
    task = await pg_db.one(
        pg.insert(Task)
        .values(Task(tenant_id=t.tenant_id, assignee_id=alice.member_id, title="Ship v1"))
        .returning(Task)
    )
    assert task.assignee_id == alice.member_id

    # Deleting Alice triggers PG 15 `ON DELETE SET NULL ("assignee_id")`:
    # `tenant_id` stays NOT NULL while ONLY `assignee_id` becomes NULL!
    await pg_db.execute(pg.delete(Member).where(Member.member_id == alice.member_id))
    after = await pg_db.one(pg.select(Task).where(Task.task_id == task.task_id))
    assert after.tenant_id == t.tenant_id
    assert after.assignee_id is None


async def test_using_joins_and_join_lint(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Tenant, Member, Task, Order, OrderItem, UnindexedNote)

    t = await pg_db.one(pg.insert(Tenant).values(Tenant(slug="beta")).returning(Tenant))
    bob = await pg_db.one(
        pg.insert(Member).values(Member(tenant_id=t.tenant_id, name="Bob")).returning(Member)
    )
    await pg_db.one(
        pg.insert(Task)
        .values(Task(tenant_id=t.tenant_id, assignee_id=bob.member_id, title="Review PR"))
        .returning(Task)
    )
    order = await pg_db.one(
        pg.insert(Order).values(Order(tenant_id=t.tenant_id, status="paid")).returning(Order)
    )
    await pg_db.all(
        pg.insert_many(
            OrderItem,
            [
                OrderItem(
                    tenant_id=t.tenant_id,
                    order_id=order.order_id,
                    line_no=1,
                    sku="BOOK-1",
                    amount=Decimal("29.00"),
                ),
                OrderItem(
                    tenant_id=t.tenant_id,
                    order_id=order.order_id,
                    line_no=2,
                    sku="MUG-2",
                    amount=Decimal("12.50"),
                ),
            ],
        ).returning(OrderItem)
    )
    await pg_db.one(
        pg.insert(UnindexedNote)
        .values(UnindexedNote(tenant_id=t.tenant_id, order_id=order.order_id, body="vip"))
        .returning(UnindexedNote)
    )

    # Symmetric composite FK -> emits `INNER JOIN "order_item" USING ("tenant_id", "order_id")`!
    q_using = (
        pg.select(Order)
        .join(OrderItem, require_using=True)
        .columns(Order.order_id, Order.status, OrderItem.sku, OrderItem.amount)
        .where(Order.tenant_id == t.tenant_id)
        .order_by(OrderItem.line_no.asc())
        .tag("composite.order_lines_using")
    )
    lines = await pg_db.all(q_using)
    assert lines == pg_snapshot(name="order_lines_using")
    compiled_using = pg_db._compile(q_using)
    assert 'USING ("tenant_id", "order_id")' in compiled_using.sql

    plan_using = await pg_db.explain(q_using, disable_seqscan=True)
    plan_using.assert_no_seq_scan()
    plan_using.assert_uses_index("order_item_tenant_id_order_id_line_no_key")

    # Role-named asymmetric FK (`assignee_id` -> `member_id`):
    # `require_using=True` fails loudly via JoinLintError; default emits clean `LEFT JOIN ... ON`.
    with pytest.raises(pg.JoinLintError, match="require_using=True"):
        pg.select(Task).join(Member, kind="left", require_using=True)

    q_on = (
        pg.select(Task)
        .join(Member, kind="left")
        .columns(Task.title, Member.name)
        .where(Task.tenant_id == t.tenant_id)
        .tag("composite.tasks_with_assignee")
    )
    assigned = await pg_db.all(q_on)
    assert assigned == [("Review PR", "Bob")]
    plan_on = await pg_db.explain(q_on, disable_seqscan=True)
    plan_on.assert_no_seq_scan()

    # Unindexed FK (`auto_index=False`): blocked by JoinLint until explicitly acknowledged!
    q_unindexed = (
        pg.select(Order)
        .join(UnindexedNote)
        .columns(Order.order_id, UnindexedNote.body)
        .where(Order.tenant_id == t.tenant_id)
    )
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        await pg_db.all(q_unindexed)

    notes = await pg_db.all(q_unindexed.allow_seq_scan(reason="small admin export"))
    assert notes == [(order.order_id, "vip")]

    if pg_info.major_version == 18:
        assert plan_using == pg_snapshot(name="plan_order_lines_using")
        assert plan_on == pg_snapshot(name="plan_tasks_with_assignee")
        readme_md, schema_svg = render_scenario_readme(
            title="Composite Foreign Keys, PG 15 `SET NULL (col)`, `USING` Joins & `JoinLint`",
            overview=(
                "Every table owns its own `<table_name>_id` PK while composite `UNIQUE` "
                "constraints back multi-tenant composite FKs, PG 15 column-targeted "
                "`ON DELETE SET NULL (assignee_id)`, automatic `JOIN ... USING (...)`, "
                "`ON` fallback for role-named FKs, and compile-time `JoinLint`."
            ),
            tables=[Tenant, Member, Task, Order, OrderItem],
            records=[
                SpecRecord(
                    test_name="order_lines_using",
                    sql=plan_using.sql,
                    rtts=1,
                    plan_summary=plan_using.summary(),
                ),
                SpecRecord(
                    test_name="tasks_with_assignee",
                    sql=plan_on.sql,
                    rtts=1,
                    plan_summary=plan_on.summary(),
                ),
            ],
            test_file="test_composite.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )
