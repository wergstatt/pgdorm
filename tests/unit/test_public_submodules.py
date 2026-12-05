from typing import assert_type

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.model as model
import pgdorm.query as query
import pgdorm.runtime as runtime
import pgdorm.typing as pgt
from tests.test_support.dorm import Region


def test_public_submodule_imports_and_typing_facade() -> None:
    sel: pgt.Select[Region] = query.select(Region).where(Region.name == "a")
    assert_type(sel, pgt.Select[Region])
    read_q: pgt.ReadQuery[Region] = sel
    exec_q: pgt.Executable[Region] = read_q
    assert isinstance(exec_q, query.ReadQuery)

    ins: pgt.Insert[Region] = query.insert(Region).values(Region(code="EU", name="b"))
    ret: pgt.Returning[tuple[int, str]] = ins.returning(Region.region_id, Region.name)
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
