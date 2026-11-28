from typing import assert_type

import pgdorm as pg
from tests.sql.graph.schema import OrgNode, Project


async def _check_graph_types(pool: pg.Pool) -> None:
    c = pg.cte("roots", pg.select(OrgNode).where(OrgNode.parent_id.is_null()))
    assert_type(c, pg.Cte)
    assert_type(c.col("name"), pg.Expr[pg.PgValue])
    assert_type(c.col("name", str), pg.Expr[str])

    wq = pg.with_(c, query=pg.select(OrgNode))
    assert_type(wq, pg.WithQuery[OrgNode])
    wq_rows = await pool.all(wq)
    assert_type(wq_rows, list[OrgNode])

    u = pg.union_all(pg.select(OrgNode), pg.select(OrgNode))
    assert_type(u, pg.SetOp[OrgNode])
    u_rows = await pool.all(u)
    assert_type(u_rows, list[OrgNode])

    projects_rel = pg.SplitRelation(
        name="projects",
        child_table=Project,
        child_fk=Project.org_node_id,
        parent_key=OrgNode.org_node_id,
    )
    res = await pool.split_load(pg.select(OrgNode), relations=(projects_rel,))
    assert_type(res, pg.SplitResult[OrgNode])
    assert_type(res.parents, tuple[OrgNode, ...])
    assert_type(res.for_parent(projects_rel, 1), list[Project])
