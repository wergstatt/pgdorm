from typing import assert_type

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.model as model
import pgdorm.query as query
import pgdorm.runtime as runtime
import pgdorm.typing as pgt


class _DemoItem(model.Table, name="demo_item"):
    demo_item_id: model.Col[int] = model.pk(default=model.identity())
    label: model.Col[str] = model.col()


def test_public_submodule_imports_and_typing_facade() -> None:
    sel: pgt.Select[_DemoItem] = query.select(_DemoItem).where(_DemoItem.label == "a")
    assert_type(sel, pgt.Select[_DemoItem])
    read_q: pgt.ReadQuery[_DemoItem] = sel
    exec_q: pgt.Executable[_DemoItem] = read_q
    assert isinstance(exec_q, query.ReadQuery)

    ins: pgt.Insert[_DemoItem] = query.insert(_DemoItem).values(_DemoItem(label="b"))
    ret: pgt.Returning[tuple[int, str]] = ins.returning(_DemoItem.demo_item_id, _DemoItem.label)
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
