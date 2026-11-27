import pgdorm as pg
from pgdorm import Col


class OrgNode(pg.Table):
    org_node_id: Col[int] = pg.pk(default=pg.identity())
    name: Col[str] = pg.col()
    parent_id: Col[int | None] = pg.col(default=None)

    __constraints__ = (
        pg.ForeignKey(
            local_refs=(parent_id,),
            ref_cols=(org_node_id,),
            on_delete="cascade",
        ),
    )


class Project(pg.Table):
    project_id: Col[int] = pg.pk(default=pg.identity())
    org_node_id: Col[int] = pg.fk(OrgNode.org_node_id, on_delete="cascade")
    title: Col[str] = pg.col()


class BudgetItem(pg.Table):
    budget_item_id: Col[int] = pg.pk(default=pg.identity())
    org_node_id: Col[int] = pg.fk(OrgNode.org_node_id, on_delete="cascade")
    label: Col[str] = pg.col()
    cents: Col[int] = pg.col()
