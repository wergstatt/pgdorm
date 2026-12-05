from typing import assert_type

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.model as model
import pgdorm.query as query
import pgdorm.runtime as runtime
import pgdorm.typing as pgt


class DemoItem(model.Table, schema="public"):
    demo_item_id: model.Col[int] = model.pk(default=model.identity())
    label: model.Col[str] = model.col()


def test_public_submodule_imports_and_typing_facade() -> None:
    sel: pgt.Select[DemoItem] = query.select(DemoItem).where(DemoItem.label == "a")
    assert_type(sel, pgt.Select[DemoItem])
    read_q: pgt.ReadQuery[DemoItem] = sel
    exec_q: pgt.Executable[DemoItem] = read_q
    assert isinstance(exec_q, query.ReadQuery)

    ins: pgt.Insert[DemoItem] = query.insert(DemoItem).values(DemoItem(label="b"))
    ret: pgt.Returning[tuple[int, str]] = ins.returning(DemoItem.demo_item_id, DemoItem.label)
    assert_type(ret, pgt.Returning[tuple[int, str]])
    assert isinstance(ret, query.Executable)
    assert not isinstance(ret, query.ReadQuery)

    # Migration symbols live under `pgdorm.migrate`, not root `pgdorm`.
    assert not hasattr(pg, "Migration")
    assert not hasattr(pg, "PgClass")
    assert hasattr(pgm, "Migration")
    assert hasattr(runtime, "Pool")
    assert pgt.Pool is runtime.Pool
    assert pgt.Table is model.Table
    assert pgt.Executable is query.Executable
    assert pgt.ReadQuery is query.ReadQuery
    assert pgt.Returning is query.Returning
